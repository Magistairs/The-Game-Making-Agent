"""Whether a project's runner is alive: running, idle, stuck or stopped, with evidence.

--project-dir DIR  The project to check (default: the current folder).
--all              Every project of ~/.tgma/projects.json.
--json             Print the result as JSON.

running  a runner process of the project is alive and moving.
idle     no runner process, and its schedule (systemd timer, scheduled task or launchd job) is
         active.
stuck    a runner process is alive, but a child that is not an agent (gh, git, a test
         command...) runs past its bound, or there is no runner.log line and no status.json
         update for SILENT_MINUTES while no agent (claude, agy) runs. A long agent run is
         not stuck.
stopped  no runner process and no active schedule.

Evidence: age of the last runner.log line and of status.json updatedAt, the schedule and
its next run, and the runner's children with their elapsed time. See docs/runner.md#liveness.
"""
import kit

import argparse
import datetime
import json
import os
import re
import sys

import pause_flag
import project_registry
import runner_test_check

SILENT_MINUTES = 30
GIT_BOUND_MINUTES = 30
GRACE_MINUTES = 5
AGENTS = ('claude', 'agy')
_ON_WINDOWS = os.name == 'nt'

REASONS = {
    'child': '{name} running for {elapsed} (limit {bound})', 'silent': 'no log for {age}, no agent running',
    'paused': 'paused', 'scheduled': 'next run {next}', 'unscheduled': 'no runner process and no active schedule',
    'moving': 'last log {age} ago', 'agent': '{name} running for {elapsed}',
}


def format_duration(seconds):
    """'4 h 52 min', '12 min', '40 s'."""
    seconds = int(max(0, seconds or 0))
    if seconds < 60:
        return '{} s'.format(seconds)
    minutes = seconds // 60
    if minutes < 60:
        return '{} min'.format(minutes)
    return '{} h {} min'.format(minutes // 60, minutes % 60)


def _elapsed_seconds(text):
    """Seconds of a ps etime value: [[dd-]hh:]mm:ss."""
    days, _, rest = text.strip().rpartition('-')
    parts = [int(part) for part in rest.split(':')]
    while len(parts) < 3:
        parts.insert(0, 0)
    return int(days or 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def list_processes():
    """Every process: [{pid, ppid, elapsed (seconds), args}]. Empty when it cannot be read."""
    found = []
    if _ON_WINDOWS:
        script = ('Get-CimInstance Win32_Process | ForEach-Object { [pscustomobject]@{pid=$_.ProcessId;'
                  'ppid=$_.ParentProcessId;elapsed=[int]((Get-Date)-$_.CreationDate).TotalSeconds;'
                  'args=$_.CommandLine} } | ConvertTo-Json -Compress')
        done = kit.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script], timeout=60)
        try:
            rows = json.loads(done.out or '[]') if done.code == 0 else []
        except ValueError:
            rows = []
        for row in rows if isinstance(rows, list) else [rows]:
            if isinstance(row, dict) and row.get('pid'):
                found.append({'pid': int(row['pid']), 'ppid': int(row.get('ppid') or 0),
                              'elapsed': int(row.get('elapsed') or 0), 'args': row.get('args') or ''})
        return found
    done = kit.run(['ps', '-A', '-o', 'pid=', '-o', 'ppid=', '-o', 'etime=', '-o', 'args='], timeout=60)
    for line in done.lines if done.code == 0 else []:
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        try:
            found.append({'pid': int(parts[0]), 'ppid': int(parts[1]), 'elapsed': _elapsed_seconds(parts[2]),
                          'args': parts[3] if len(parts) > 3 else ''})
        except ValueError:
            continue
    return found


def _runner_roots(processes, project_dir):
    """The runner.py processes of the project (the main one and its lanes)."""
    roots = []
    for process in processes:
        args = process['args']
        if 'runner.py' not in args:
            continue
        # ps prints no quotes: a path with spaces goes on up to the next option.
        match = re.search(r'--project-dir[ =](?:"([^"]+)"|(.+?)(?=\s+--[a-z]|\s*$))', args)
        if match and kit.same_path(match.group(1) or match.group(2), project_dir):
            roots.append(process)
    return roots


def _program(args):
    """The program name of a command line, lowercase and without .exe: 'gh', 'git', 'claude'."""
    text = args.strip()
    first = text[1:].split('"', 1)[0] if text.startswith('"') else text.split(' ', 1)[0]
    return re.sub(r'\.(exe|cmd|bat)$', '', os.path.basename(first.replace('\\', '/')), flags=re.I).lower()


def _kind(args):
    """'agent' for claude or agy (a node wrapper of them too), else the program name."""
    program = _program(args)
    if program in AGENTS:
        return 'agent'
    if program in ('node', 'bun') and re.search(r'[\\/](claude|agy)(-code)?[\\/]|[\\/](claude|agy)(\.js)?\b', args, re.I):
        return 'agent'
    return program


def _test_bound_minutes(project_dir):
    config = kit.read_json(kit.config_path(project_dir), {})
    toolchain = config.get('toolchain') if isinstance(config, dict) else None
    value = toolchain.get('testTimeoutMinutes') if isinstance(toolchain, dict) else None
    return value if isinstance(value, (int, float)) and value > 0 else runner_test_check.TEST_TIMEOUT_MINUTES


def _bound_seconds(kind, project_dir):
    if kind == 'gh':
        return kit.GH_TIMEOUT + GRACE_MINUTES * 60
    if kind == 'git':
        return GIT_BOUND_MINUTES * 60
    return (_test_bound_minutes(project_dir) + GRACE_MINUTES) * 60


def get_children(processes, roots, project_dir):
    """The runner's descendants, not under an agent (an agent's own tools are its business)
    and not runner.py lanes: [{pid, name, kind, elapsed, bound}] (bound None for an agent)."""
    by_parent = {}
    for process in processes:
        by_parent.setdefault(process['ppid'], []).append(process)
    root_ids = {root['pid'] for root in roots}
    children = []
    pending = [child for root in roots for child in by_parent.get(root['pid'], [])]
    seen = set()
    while pending:
        process = pending.pop(0)
        if process['pid'] in seen or process['pid'] in root_ids:
            continue
        seen.add(process['pid'])
        if process['args'].startswith('['):
            continue  # an exited child not yet reaped: it holds nothing
        kind = _kind(process['args'])
        if kind in ('python', 'python3', 'py') and 'runner.py' in process['args']:
            continue
        if kind == 'caffeinate':
            continue  # keeps a Mac awake for the whole run (runner_quota_sleep.py): it has no time limit
        children.append({'pid': process['pid'], 'name': _program(process['args']), 'kind': kind,
                         'elapsed': process['elapsed'],
                         'bound': None if kind == 'agent' else _bound_seconds(kind, project_dir)})
        if kind != 'agent':
            pending.extend(by_parent.get(process['pid'], []))
    return children


def _age(moment, now):
    return None if moment is None else max(0, (now - moment).total_seconds())


def _log_time(project_dir):
    path = kit.project_path(project_dir, 'state', 'runner.log')
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(path), datetime.timezone.utc)
    except OSError:
        return None


def _status_time(project_dir):
    doc = kit.read_json(kit.project_path(project_dir, 'state', 'status.json'), {})
    value = doc.get('updatedAt') if isinstance(doc, dict) else None
    return kit.parse_time(value) if isinstance(value, str) else None


def get_health(project_dir, processes=None, schedule=None, now=None):
    """{project, verdict, reason: {key, ...}, logAge, statusAge, runnerPids, schedule:
    {registered, active, next}, children}. 'processes' and 'schedule' are read when None."""
    now = now or kit.utc_now()
    if processes is None:
        processes = list_processes()
    roots = _runner_roots(processes, project_dir)
    children = get_children(processes, roots, project_dir)
    log_age = _age(_log_time(project_dir), now)
    status_age = _age(_status_time(project_dir), now)
    if schedule is None and not roots:
        schedule = project_registry.get_runner_schedule(project_dir)
    schedule = schedule or {}
    result = {'project': project_dir, 'logAge': log_age, 'statusAge': status_age,
              'runnerPids': [root['pid'] for root in roots], 'children': children,
              'schedule': {'registered': bool(schedule.get('registered')), 'active': bool(schedule.get('active')),
                           'next': schedule['next'].isoformat() if schedule.get('next') else None}}
    # launchd does not tell the time of the next run.
    unknown = 'within {} minutes'.format(schedule['every']) if schedule.get('every') else '?'
    agents = [child for child in children if child['kind'] == 'agent']
    over = [child for child in children if child['bound'] is not None and child['elapsed'] > child['bound']]
    ages = [age for age in (log_age, status_age) if age is not None]
    paused = pause_flag.test_pause_flag(kit.project_path(project_dir, 'state', 'pause'))
    if roots and over:
        worst = max(over, key=lambda child: child['elapsed'] - child['bound'])
        result.update(verdict='stuck', reason={'key': 'child', 'name': worst['name'], 'elapsed': worst['elapsed'],
                                               'bound': worst['bound']})
    elif roots and not agents and ages and min(ages) > SILENT_MINUTES * 60:
        result.update(verdict='stuck', reason={'key': 'silent', 'age': min(ages)})
    elif roots:
        if agents:
            longest = max(agents, key=lambda child: child['elapsed'])
            reason = {'key': 'agent', 'name': longest['name'], 'elapsed': longest['elapsed']}
        else:
            reason = {'key': 'moving', 'age': min(ages) if ages else 0}
        result.update(verdict='running', reason=reason)
    elif paused or (schedule.get('registered') and schedule.get('active')):
        result.update(verdict='idle', reason={'key': 'paused'} if paused else {
            'key': 'scheduled', 'next': result['schedule']['next'] or unknown})
    else:
        result.update(verdict='stopped', reason={'key': 'unscheduled'})
    return result


def format_reason(health):
    """The reason of a get_health result as text."""
    reason = dict(health.get('reason') or {'key': 'unscheduled'})
    for key in ('elapsed', 'bound', 'age'):
        if key in reason:
            reason[key] = format_duration(reason[key])
    if re.match(r'\d{4}-', reason.get('next') or ''):
        reason['next'] = reason['next'][:16].replace('T', ' ')
    return REASONS[reason['key']].format(**reason)


def format_lines(health):
    """The text report of one project."""
    def age(value):
        return format_duration(value) + ' ago' if value is not None else 'none'
    lines = ['{}: {} - {}'.format(os.path.basename(health['project'].rstrip('\\/')), health['verdict'],
                                  format_reason(health)),
             '  runner.log last line: {}; status.json updatedAt: {}'.format(age(health['logAge']), age(health['statusAge'])),
             '  runner processes: {}'.format(', '.join(str(pid) for pid in health['runnerPids']) or 'none')]
    schedule = health['schedule']
    if not health['runnerPids']:
        lines.append('  schedule: {}{}'.format(
            'active' if schedule['active'] else ('inactive' if schedule['registered'] else 'not registered'),
            ', next run ' + schedule['next'] if schedule['next'] else ''))
    for child in health['children']:
        lines.append('  child {} {} ({}): {}{}'.format(
            child['pid'], child['name'], child['kind'], format_duration(child['elapsed']),
            '' if child['bound'] is None else ' / limit ' + format_duration(child['bound'])))
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--project-dir', default='.')
    parser.add_argument('--all', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    projects = project_registry.read_tgma_registry() if args.all else [os.path.abspath(args.project_dir)]
    processes = list_processes()
    results = [get_health(project, processes) for project in projects if os.path.isdir(project)]
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for health in results:
            print('\n'.join(format_lines(health)))
    return 1 if [health for health in results if health['verdict'] in ('stuck', 'stopped')] else 0


if __name__ == '__main__':
    sys.exit(main())
