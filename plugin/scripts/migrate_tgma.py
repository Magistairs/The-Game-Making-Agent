"""Moves a machine, or a project, set up under the kit's old name (kit.OLD_NAME) and its
former PowerShell scripts to tgma and its Python scripts (#1173). The order is in
docs/plugin-updates.md: the machine first, then each project.

--machine
    The user folders move to their new name (~/.<old> -> ~/.tgma, and the kit's folders in
    the user's config and local data folders), merged when both exist (kit.merge_folder).
    Claude Code's installations of the plugin under the old name (user scope, and the
    project and local scopes of each registered project) are installed again under the new
    name with the claude command, then removed. Then, for each project of the registry: the
    runner schedule registered under the old name or starting the PowerShell runner is
    registered again through register_runner (which removes the old one) and keeps its
    interval and its on/off state; a tray of the old kit is stopped, its logon entry
    replaced through start_tray, and the tray started again. Last, an entry of the
    Antigravity skills.json (~/.gemini/config) that names the old plugin folder gets the new
    one. Refused while a runner has a run in progress.
--project-dir DIR
    Prepares the project's migration on a branch (tgma/issue-<n> with --issue, else
    tgma/migrate-tgma) in a temporary git worktree: the project's checkout (its branch,
    index, work tree and untracked files) is never changed. There, the tracked files of
    .<old>/ move to .tgma/ with git mv, and the old name is rewritten in the project's
    rules and settings (markdown files, .claude/, .github/, .agents/, .tgma/, ignore files,
    .mcp.json) with the rules of rename_rules.py; a line that starts a kit PowerShell script
    starts its Python twin. One commit. The untracked files of the old folder (state, logs)
    are not moved: the kit does it at its next start once the PR is merged
    (kit.adopt_old_state). Refused while the runner has a run in progress there, or when
    the work tree has changes not committed.
--issue N       The ticket of the project's migration: the branch name, and 'Closes #N'.
--open-pr       Also push the branch and open the pull request. Never pushes the base branch.
--dry-run       Says every move, rewrite, removal and install, and does none.
--json          The report as JSON.

Every step reports 'done', 'already done' or 'skipped: <why>' ('to do' in a dry run). A
second run changes nothing and says so.
"""
import kit

import argparse
import contextlib
import io
import os
import re
import shlex
import shutil
import sys
import tempfile

import project_registry
import register_runner
import rename_rules
import runner_queue
import start_runner
import start_tray

DONE = 'done'
ALREADY = 'already done'
TO_DO = 'to do'
# What a schedule or a logon entry of the former PowerShell kit starts.
POWERSHELL_MARKS = ('.ps1', 'pwsh')
# The tray programs of the former kit.
OLD_TRAY_SCRIPTS = ('tray.ps1', 'tray-linux.py')
DEFAULT_INTERVAL = 15


class Refused(kit.KitError):
    """The migration cannot start: the message says why."""


class Report:
    """The steps of one migration, in order."""

    def __init__(self, mode, dry_run):
        self.mode = mode
        self.dry_run = dry_run
        self.steps = []

    def add(self, step, target, status, detail=''):
        self.steps.append({'step': step, 'target': target, 'status': status, 'detail': detail})

    def do(self, step, target, action, detail=''):
        """Runs 'action' (unless dry run) and records the step. What the action prints is
        kept as its detail; an error is recorded as 'skipped: failed: ...'."""
        if self.dry_run:
            self.add(step, target, TO_DO, detail)
            return True
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer):
                result = action()
        except Exception as error:
            said = ' '.join(buffer.getvalue().split())
            self.add(step, target, 'skipped: failed: {}'.format(error), (detail + ' ' + said).strip())
            return False
        said = ' '.join(buffer.getvalue().split())
        if isinstance(result, str) and result:
            said = (said + ' ' + result).strip()
        self.add(step, target, DONE, (detail + ' ' + said).strip() if said else detail)
        return True

    def changed(self):
        return any(step['status'] in (DONE, TO_DO) for step in self.steps)

    def failed(self):
        return any(step['status'].startswith('skipped: failed') for step in self.steps)

    def lines(self):
        out = []
        for step in self.steps:
            line = '{}: {} {}'.format(step['status'], step['step'], step['target']).rstrip()
            if step['detail']:
                line += ' ({})'.format(step['detail'])
            out.append(line)
        if not self.changed():
            out.append('Nothing to change: this {} is already migrated.'.format(self.mode))
        elif self.dry_run:
            out.append('Dry run: nothing was changed.')
        return out

    def document(self):
        return {'mode': self.mode, 'dryRun': self.dry_run, 'changed': self.changed(), 'steps': self.steps}


# ---------------------------------------------------------------- shared

def runs_in_progress(project_dir):
    """The PIDs of the runner processes alive in the project: those of its lock files
    (runner.lock and the lanes', start_runner.get_lock_pid) and the runnerPid of its
    status.json, under both kit folders."""
    found = set()
    for name in kit.names():
        state = os.path.join(project_dir, '.' + name, 'state')
        if not os.path.isdir(state):
            continue
        pids = [start_runner.get_lock_pid(os.path.join(state, entry)) for entry in sorted(os.listdir(state))
                if entry.startswith('runner') and entry.endswith('.lock')]
        status = kit.read_json(os.path.join(state, 'status.json'))
        if isinstance(status, dict):
            pids.append(status.get('runnerPid'))
        for pid in pids:
            if runner_queue.test_process_alive(pid) and str(pid) != str(os.getpid()):
                found.add(int(pid))
    return sorted(found)


# ---------------------------------------------------------------- machine: folders

def user_folder_pairs(home):
    """(label, old folder, new folder) of each kit folder of the user: in the home folder,
    and in the user's config and local data folders."""
    pairs = [('user folder', os.path.join(home, '.' + kit.OLD_NAME), os.path.join(home, '.' + kit.NAME))]
    bases = []
    try:
        import dashboard_model
        bases.append(('config folder', os.path.dirname(dashboard_model.config_dir())))
    except Exception:
        pass
    try:
        import runner_test_check
        local = runner_test_check._local_data_dir()
        if local:
            bases.append(('local data folder', local))
    except Exception:
        pass
    for label, base in bases:
        if base:
            pairs.append((label, os.path.join(base, kit.OLD_NAME), os.path.join(base, kit.NAME)))
    return pairs


def migrate_folder(report, label, old, new):
    if not os.path.isdir(old):
        if os.path.isdir(new):
            report.add('move ' + label, new, ALREADY)
        else:
            report.add('move ' + label, old, 'skipped: there is none')
        return

    def move():
        counts, errors = kit.merge_folder(old, new)
        text = '{} moved, {} identical dropped, {} kept beside as *.from-{}'.format(
            counts['moved'], counts['same'], counts['beside'], kit.OLD_NAME)
        if counts['left']:
            raise kit.KitError('{}; {} left in {}: {}'.format(text, counts['left'], old, '; '.join(errors[:3])))
        return text
    report.do('move ' + label, '{} -> {}'.format(old, new), move,
              'merged into the existing folder' if os.path.isdir(new) else '')


# ---------------------------------------------------------------- machine: the plugin

def _plugin_commands(scope, folder):
    """The commands that move one installation, as a human types them."""
    return 'cd "{}" && claude plugin install {}@{} --scope {} && claude plugin uninstall {}@{} --scope {}'.format(
        folder, kit.NAME, kit.MARKETPLACE, scope, kit.OLD_NAME, kit.MARKETPLACE, scope)


def migrate_plugin(report, home, projects):
    """Claude Code keeps the plugin per scope (user) and per project (project, local): each
    installation under the old name is installed again under the new name, then removed.
    The entries of folders that are not registered projects (old worktrees) are left alone."""
    path = kit.installed_plugins_path(home)
    document = kit.read_json(path)
    old_entries = kit.plugin_entries(document, kit.OLD_NAME)
    new_entries = kit.plugin_entries(document, kit.NAME)
    if not old_entries:
        report.add('plugin', path, ALREADY if new_entries else 'skipped: not installed under the old name')
        return
    targets, others = [], 0
    for entry in old_entries:
        scope = entry.get('scope') or 'user'
        if scope == 'user':
            target = ('user', home)
        else:
            folder = entry.get('projectPath') or ''
            known = [project for project in projects if folder and kit.same_path(project, folder)]
            if not known:
                others += 1
                continue
            target = (scope, known[0])
        if target not in targets:
            targets.append(target)
    pending = []
    for scope, folder in targets:
        label = '{} scope{}'.format(scope, '' if scope == 'user' else ' of ' + folder)
        installed = [entry for entry in new_entries if (entry.get('scope') or 'user') == scope
                     and (scope == 'user' or kit.same_path(entry.get('projectPath') or '', folder))]
        if installed:
            report.add('plugin', label, ALREADY)
        else:
            pending.append((scope, folder, label))
    if others:
        report.add('plugin', '{} other installation{}'.format(others, '' if others == 1 else 's'),
                   'skipped: their folders are not registered projects (old worktrees): left alone')
    if not pending:
        return
    if report.dry_run:
        report.add('plugin marketplace', kit.MARKETPLACE, TO_DO, 'claude plugin marketplace update ' + kit.MARKETPLACE)
        for scope, folder, label in pending:
            report.add('plugin', label, TO_DO, _plugin_commands(scope, folder))
        return
    update = kit.run(['claude', 'plugin', 'marketplace', 'update', kit.MARKETPLACE])
    if update.code == kit.NOT_FOUND:
        for scope, folder, label in pending:
            report.add('plugin', label, 'skipped: claude is not found; type: ' + _plugin_commands(scope, folder))
        return
    report.add('plugin marketplace', kit.MARKETPLACE, DONE if update.ok else
               'skipped: failed: claude plugin marketplace update {} (exit code {}): {}'.format(
                   kit.MARKETPLACE, update.code, update.err.strip()[:200]))
    for scope, folder, label in pending:
        install = kit.run(['claude', 'plugin', 'install', '{}@{}'.format(kit.NAME, kit.MARKETPLACE), '--scope', scope], cwd=folder)
        if not install.ok:
            report.add('plugin', label, 'skipped: failed: the install ended with exit code {}: {}; type: {}'.format(
                install.code, (install.err or install.out).strip()[:200], _plugin_commands(scope, folder)))
            continue
        remove = kit.run(['claude', 'plugin', 'uninstall', '{}@{}'.format(kit.OLD_NAME, kit.MARKETPLACE), '--scope', scope],
                         cwd=folder)
        if not remove.ok:
            report.add('plugin', label, 'skipped: failed: installed under the new name, but the uninstall ended with '
                                        'exit code {}; type: cd "{}" && claude plugin uninstall {}@{} --scope {}'.format(
                                            remove.code, folder, kit.OLD_NAME, kit.MARKETPLACE, scope))
            continue
        report.add('plugin', label, DONE, 'installed {0}@{2}, uninstalled {1}@{2}'.format(kit.NAME, kit.OLD_NAME, kit.MARKETPLACE))


# ---------------------------------------------------------------- machine: runner schedule

_TASK_READ = '''$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskName ([WildcardPattern]::Escape($env:TGMA_TASK_NAME)) -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $task) { exit 0 }
'State=' + [string]$task.State
foreach ($action in @($task.Actions)) { 'Command=' + [string]$action.Execute + ' ' + [string]$action.Arguments }
foreach ($trigger in @($task.Triggers)) { if ($trigger.Repetition -and $trigger.Repetition.Interval) { 'Interval=' + [string]$trigger.Repetition.Interval } }
'''

_TASK_DISABLE = '''$ErrorActionPreference = 'Stop'
Disable-ScheduledTask -TaskName $env:TGMA_TASK_NAME | Out-Null
'''


def read_windows_task(name):
    """{'active', 'command', 'interval'} of a scheduled task, or None when there is none."""
    values = {}
    for line in register_runner.invoke_task_script(_TASK_READ, {'TGMA_TASK_NAME': name}):
        key, _, value = line.partition('=')
        values.setdefault(key, value)
    if 'State' not in values:
        return None
    interval = re.match(r'^PT(?:(\d+)H)?(?:(\d+)M)?$', values.get('Interval', ''))
    minutes = (int(interval.group(1) or 0) * 60 + int(interval.group(2) or 0)) if interval else 0
    return {'active': values['State'].lower() != 'disabled', 'command': values.get('Command', ''),
            'interval': minutes or DEFAULT_INTERVAL}


def read_systemd_unit(unit, schedule_name, project_dir):
    """{'active', 'command', 'interval'} of a runner timer and its service, or None when the
    timer file is missing."""
    folder = register_runner.get_systemd_user_folder()
    timer = kit.read_text(os.path.join(folder, unit + '.timer'))
    if timer is None:
        return None
    service = kit.read_text(os.path.join(folder, unit + '.service')) or ''
    command = ' '.join(line[len('ExecStart='):] for line in service.splitlines() if line.startswith('ExecStart='))
    interval = re.search(r'^OnUnitActiveSec=(\d+)min\s*$', timer, re.MULTILINE)
    active = project_registry.get_runner_schedule(project_dir, [schedule_name])['active']
    return {'active': active, 'command': command, 'interval': int(interval.group(1)) if interval else DEFAULT_INTERVAL}


def read_schedule(project_dir, index):
    """The runner schedule under the kit's name (index 0) or its old one (1), or None."""
    schedule_name = project_registry.get_runner_schedule_names(project_dir)[index]
    if os.name == 'nt':
        return read_windows_task(schedule_name)
    return read_systemd_unit(register_runner.get_runner_unit_names(project_dir)[index], schedule_name, project_dir)


def disable_schedule(project_dir):
    """Turns the kit's schedule of the project off, as it was before the migration."""
    if os.name == 'nt':
        register_runner.invoke_task_script(_TASK_DISABLE, {'TGMA_TASK_NAME': project_registry.get_runner_schedule_name(project_dir)})
    else:
        register_runner.invoke_systemctl(['disable', '--now', project_registry.get_runner_schedule_name(project_dir)])


_KIT_SCRIPT_PATH = re.compile(
    r'(?P<dir>[^\s"\']*[\\/]scripts)[\\/]+(?:runner[\\/]+)?(?:runner|tray|tray-linux|start-tray|start_tray|start-runner|start_runner)'
    r'\.(?:ps1|py)\b', re.IGNORECASE)


_CACHED_PLUGIN = re.compile(r'^(?P<cache>.*[\\/]plugins[\\/]cache[\\/][^\\/]+)[\\/](?P<plugin>[^\\/]+)[\\/][^\\/]+[\\/]scripts$')


def kit_copy(scripts_dir):
    """What tells one copy of the kit from another: its scripts folder, or, for a plugin
    installed from a marketplace (<config>/plugins/cache/<marketplace>/<plugin>/<version>/
    scripts), the cache folder of its marketplace: the plugin under its old name and under
    its name, in any version, is one copy."""
    folder = os.path.abspath(os.path.expanduser(scripts_dir))
    cached = _CACHED_PLUGIN.match(folder)
    if cached and cached.group('plugin').lower() in kit.names():
        return cached.group('cache')
    return folder


def other_kit_copy(command):
    """The scripts folder of another copy of the kit that this command line starts (a plugin
    installed for another Claude configuration, another checkout), or None when it starts
    this copy or names no kit script. Such a schedule or tray belongs to that copy: its own
    migrate_tgma.py moves it, with its own settings."""
    for match in _KIT_SCRIPT_PATH.finditer(command or ''):
        folder = match.group('dir')
        if not kit.same_path(kit_copy(folder), kit_copy(kit.SCRIPTS_DIR)):
            return folder
    return None


OTHER_COPY = "skipped: it starts another copy of the kit ({}): run that copy's migrate_tgma.py --machine"


def move_unit_overrides(project_dir):
    """The user's own settings of the old service (its systemd drop-in folder) follow it to
    the new name. Returns a line when it moved them."""
    if os.name == 'nt':
        return ''
    new_unit, old_unit = register_runner.get_runner_unit_names(project_dir)[:2]
    folder = register_runner.get_systemd_user_folder()
    old = os.path.join(folder, old_unit + '.service.d')
    new = os.path.join(folder, new_unit + '.service.d')
    if not os.path.isdir(old) or os.path.exists(new):
        return ''
    shutil.move(old, new)
    register_runner.invoke_systemctl(['daemon-reload'])
    return 'moved {}.service.d'.format(old_unit)


def is_powershell(command):
    return any(mark in (command or '').lower() for mark in POWERSHELL_MARKS)


def migrate_schedule(report, project_dir):
    target = project_registry.get_runner_schedule_name(project_dir)
    try:
        new = read_schedule(project_dir, 0)
        old = read_schedule(project_dir, 1)
    except Exception as error:
        report.add('runner schedule', target, 'skipped: failed: could not read it: {}'.format(error))
        return
    if old is None and new is None:
        report.add('runner schedule', target, 'skipped: no runner schedule is registered')
        return
    if old is None and not is_powershell(new['command']):
        report.add('runner schedule', target, ALREADY)
        return
    was = old or new
    if old is not None and new is not None and not is_powershell(new['command']):
        was = new
    other = other_kit_copy((old or new)['command'])
    if other:
        report.add('runner schedule', target, OTHER_COPY.format(other))
        return
    detail = 'register_runner, every {} minutes'.format(was['interval'])
    if old is not None:
        detail += '; removes ' + project_registry.get_runner_schedule_names(project_dir)[1]
    if not was['active']:
        detail += '; stays off, as it was'

    def install():
        register_runner.register(project_dir, was['interval'])
        if not was['active']:
            disable_schedule(project_dir)
        return move_unit_overrides(project_dir)
    report.do('runner schedule', target, install, detail)


# ---------------------------------------------------------------- machine: tray

def list_processes():
    """[(pid, command line)] of the user's processes."""
    if os.name == 'nt':
        done = kit.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                        'Get-CimInstance Win32_Process | ForEach-Object { [string]$_.ProcessId + "`t" + [string]$_.CommandLine }'])
        rows = [line.split('\t', 1) for line in done.lines if '\t' in line]
        return [(int(pid), command) for pid, command in rows if pid.strip().isdigit()]
    found = []
    for entry in os.listdir('/proc') if os.path.isdir('/proc') else []:
        if not entry.isdigit():
            continue
        try:
            with open(os.path.join('/proc', entry, 'cmdline'), 'rb') as stream:
                # Quoted as a shell would, so that an argument with a space stays one argument.
                command = shlex.join(part for part in stream.read().decode('utf-8', errors='replace').split('\0') if part)
        except OSError:
            continue
        if command:
            found.append((int(entry), command))
    return found


def stop_process(pid):
    if os.name == 'nt':
        kit.run(['taskkill', '/PID', str(pid), '/T', '/F'], check=True)
    else:
        import signal
        os.kill(pid, signal.SIGTERM)


def shows_project(command, project_dir):
    """True when the command line of a tray names this folder as its project: the value of
    its project parameter, whole. The folder anywhere else in the line does not count (every
    tray started from the kit's checkout has the kit's folder in the path of its script)."""
    folder = os.path.normpath(project_dir)
    pattern = (r'(?<![\w-])(?i:-{1,2}project-?dir)(?:\s+|=)(?P<q>["\']?)' + re.escape(folder) + r'[\\/]?(?P=q)(?=\s|$)')
    return bool(re.search(pattern, command, re.IGNORECASE if os.name == 'nt' else 0))


def old_trays(project_dir):
    """[(pid, command line)] of the trays of the former kit that show this project."""
    return [(pid, command) for pid, command in list_processes()
            if pid != os.getpid() and any(script in command for script in OLD_TRAY_SCRIPTS)
            and shows_project(command, project_dir)]


def old_tray_processes(project_dir):
    return [pid for pid, _ in old_trays(project_dir)]


def old_logon_entries(project_dir):
    """The tray's logon entries that the former kit wrote for this project: under the old
    name, or one under the new name that still starts a former tray program."""
    leaf = re.split(r'[\\/]', os.path.normpath(project_dir))[-1]
    if os.name == 'nt':
        folder = start_tray.get_startup_folder()
        path = os.path.join(folder, '{} Tray - {}.lnk'.format(kit.OLD_NAME.upper(), leaf))
        return [path] if os.path.isfile(path) else []
    config_home = os.environ.get('XDG_CONFIG_HOME') or os.path.join(os.environ.get('HOME') or '', '.config')
    unit = re.sub(r'[^A-Za-z0-9_.-]', '-', leaf)
    found = []
    for name in kit.names():
        path = os.path.join(config_home, 'autostart', '{}-tray-{}.desktop'.format(name, unit))
        text = kit.read_text(path)
        if text is None:
            continue
        if name != kit.NAME or any(script in text for script in OLD_TRAY_SCRIPTS) or is_powershell(text):
            found.append(path)
    return found


def migrate_tray(report, project_dir):
    try:
        entries = old_logon_entries(project_dir)
        trays = old_trays(project_dir)
        texts = [command for _, command in trays] + [kit.read_text(path) or '' for path in entries if not path.endswith('.lnk')]
    except Exception as error:
        report.add('tray', project_dir, 'skipped: failed: could not read it: {}'.format(error))
        return
    others = [copy for copy in (other_kit_copy(text) for text in texts) if copy]
    if others:
        report.add('tray', project_dir, OTHER_COPY.format(others[0]))
        return
    processes = [pid for pid, _ in trays]
    if not entries and not processes:
        report.add('tray', project_dir, ALREADY, 'no tray or logon entry of the former kit')
        return
    if processes:
        def stop():
            for pid in processes:
                stop_process(pid)
        report.do('stop the former tray', project_dir, stop, 'process ' + ', '.join(str(pid) for pid in processes))
    detail = 'start_tray --at-logon; removes ' + ', '.join(entries) if entries else 'start_tray'
    report.do('tray', project_dir, lambda: '; '.join(start_tray.start_tray(project_dir, at_logon=bool(entries))), detail)


# ---------------------------------------------------------------- machine: Antigravity

def skills_manifest(home):
    return os.path.join(home, '.gemini', 'config', 'skills.json')


def migrate_skills_manifest(report, home):
    path = skills_manifest(home)
    document = kit.read_json(path)
    if not isinstance(document, dict) or not isinstance(document.get('entries'), list):
        report.add('Antigravity skills.json', path, 'skipped: there is none')
        return
    changes = []
    for entry in document['entries']:
        if not isinstance(entry, dict) or not isinstance(entry.get('path'), str):
            continue
        current = entry['path']
        renamed, _unsure = rename_rules.rename_path(current.replace('\\', '/'))
        if '\\' in current:
            renamed = renamed.replace('/', '\\')
        if renamed == current:
            continue
        if not os.path.isdir(renamed):
            report.add('Antigravity skills.json', current,
                       'skipped: {} does not exist: install the plugin under its new name first'.format(renamed))
            continue
        changes.append((entry, renamed))
    if not changes:
        if not any(step['step'] == 'Antigravity skills.json' for step in report.steps):
            report.add('Antigravity skills.json', path, ALREADY)
        return

    def write():
        for entry, renamed in changes:
            entry['path'] = renamed
        kit.write_json_atomic(path, document)
    report.do('Antigravity skills.json', path, write, '; '.join('{} -> {}'.format(e['path'], r) for e, r in changes))


def migrate_machine(dry_run=False, home=None):
    """Migrates this machine. Returns the Report. Raises Refused while a run is in progress."""
    report = Report('machine', dry_run)
    home = kit.user_home() if home is None else home
    if not home:
        raise Refused('The home folder is unknown (HOME or USERPROFILE).')
    projects = project_registry.read_tgma_registry()
    busy = [(project, pids) for project, pids in ((p, runs_in_progress(p)) for p in projects if os.path.isdir(p)) if pids]
    if busy:
        running = '; '.join('{} (pid {})'.format(project, ', '.join(str(pid) for pid in pids)) for project, pids in busy)
        if not dry_run:
            raise Refused('A runner has a run in progress: {}. Pause it (or wait for the run to end), then run this '
                          'again.'.format(running))
        # A dry run still lists what would be done: it changes nothing.
        report.add('runs in progress', running, 'skipped: the migration refuses to start while a run is in progress')
    for label, old, new in user_folder_pairs(home):
        migrate_folder(report, label, old, new)
    migrate_plugin(report, home, [p for p in projects if os.path.isdir(p)])
    for project in projects:
        if not os.path.isdir(project):
            report.add('project', project, 'skipped: the folder does not exist')
            continue
        migrate_schedule(report, project)
        migrate_tray(report, project)
    migrate_skills_manifest(report, home)
    return report


# ---------------------------------------------------------------- project

_PS_KIT_SCRIPT = re.compile(
    r'(?:(?:pwsh|powershell)(?:\.exe)?(?:\s+-(?:NoProfile|NonInteractive|NoLogo|ExecutionPolicy\s+\S+))*\s+-File\s+)?'
    r'(?P<q>\\?["\']|)(?P<dir>[^\s"\']*?scripts[\\/]+)(?P<sub>runner[\\/]+)?(?P<name>[A-Za-z0-9-]+)\.ps1(?P=q)',
    re.IGNORECASE)
_PS_PARAMETER = re.compile(r'(?<=\s)-([A-Z][A-Za-z0-9]*)\b')


def python_twin(name, runner_folder=False):
    """The kit's Python script that replaced the PowerShell script 'name' (agent-counters ->
    agent_counters, runner/merge -> runner_merge), or None when there is none."""
    twin = ('runner_' if runner_folder else '') + name.replace('-', '_').lower()
    return twin if os.path.isfile(os.path.join(kit.SCRIPTS_DIR, twin + '.py')) else None


def _kebab(name):
    return '--' + re.sub(r'(?<=[a-z0-9])(?=[A-Z])', '-', name).lower()


def rewrite_powershell_line(line):
    """A line that starts a kit PowerShell script (pwsh -File <kit>/scripts/x-y.ps1 -ProjectDir
    d) starts its Python twin (python3 <kit>/scripts/x_y.py --project-dir d). Returns (line,
    number of changes). A script without a twin, such as a project's own, stays."""
    out, last, count = [], 0, 0
    for match in _PS_KIT_SCRIPT.finditer(line):
        if match.start() < last:
            continue
        twin = python_twin(match.group('name'), bool(match.group('sub')))
        if not twin:
            continue
        quote = match.group('q')
        out.append(line[last:match.start()])
        out.append('python3 {0}{1}{2}.py{0}'.format(quote, match.group('dir'), twin))
        # Its parameters, up to the end of the value that holds the line (a JSON string ends
        # at a double quote without backslash).
        end = re.search(r'(?<!\\)"', line[match.end():])
        stop = match.end() + end.start() if end else len(line)
        out.append(_PS_PARAMETER.sub(lambda found: _kebab(found.group(1)), line[match.end():stop]))
        last = stop
        count += 1
    out.append(line[last:])
    return ''.join(out), count


def in_rewrite_scope(path):
    """True for the project's files whose references to the kit are rewritten: rules and
    docs (markdown), Claude Code settings, CI, the kit folder, ignore files."""
    parts = path.split('/')
    base = parts[-1]
    if path.lower().endswith('.md'):
        return True
    if parts[0] in ('.claude', '.github', '.agents', '.' + kit.NAME, '.' + kit.OLD_NAME):
        return True
    return base in ('.gitattributes', '.mcp.json') or (base.startswith('.') and base.endswith('ignore'))


def rewrite_text(text):
    """(new text, number of changes, undecided [(line number, line)])."""
    renamed, count, undecided = rename_rules.rename_text(text)
    out = []
    for line in renamed.splitlines(True):
        new, changes = rewrite_powershell_line(line)
        out.append(new)
        count += changes
    return ''.join(out), count, undecided


def _git_lines(project_dir, *arguments):
    done = kit.git(['-c', 'core.quotepath=off'] + list(arguments), cwd=project_dir)
    return [line for line in done.out.split('\0' if '-z' in arguments else '\n') if line]


def migration_branch(issue=None):
    return kit.ticket_branch(issue) if issue else '{}/migrate-{}'.format(kit.NAME, kit.NAME)


def _default_branch(project_dir):
    done = kit.git(['symbolic-ref', '--short', 'refs/remotes/origin/HEAD'], cwd=project_dir, check=False)
    return done.text.split('/', 1)[-1] if done.ok and done.text else 'main'


def _untracked_entries(project_dir, old_folder):
    """The untracked entries of the old folder, relative to the project."""
    done = kit.git(['-c', 'core.quotepath=off', 'ls-files', '-z', '--others', '--directory', '--', old_folder],
                   cwd=project_dir, check=False)
    return [path.rstrip('/') for path in done.out.split('\0') if path] if done.ok else []


def _branch_exists(project_dir, branch):
    return kit.git(['rev-parse', '--verify', '--quiet', 'refs/heads/' + branch], cwd=project_dir, check=False).ok


def _tracked_on(project_dir, ref, folder):
    return _git_lines(project_dir, 'ls-tree', '-r', '-z', '--name-only', ref, '--', folder)


STATE_LINE = ('not moved by this script: once the PR is merged and the checkout updated, the runner, a session or '
              'the tray moves them into {} at its start (kit.adopt_old_state)')


def migrate_project(project_dir, issue=None, open_pr=False, dry_run=False):
    """Prepares the migration of one project on a branch, in a temporary git worktree: the
    project's checkout (its branch, index, work tree and untracked files) is never changed.
    Returns the Report. Raises Refused when it cannot start."""
    report = Report('project', dry_run)
    project_dir = os.path.abspath(project_dir)
    old_folder, new_folder = '.' + kit.OLD_NAME, '.' + kit.NAME
    if not os.path.isdir(project_dir):
        raise Refused('{} does not exist.'.format(project_dir))
    top = kit.git(['rev-parse', '--show-toplevel'], cwd=project_dir, check=False)
    if not top.ok or not kit.same_path(top.text, project_dir):
        raise Refused('{} is not the root of a git checkout.'.format(project_dir))
    # A run in progress does not matter here: the checkout is not touched, and the runner
    # works in its own worktrees.
    tracked_old = _git_lines(project_dir, 'ls-files', '-z', '--', old_folder)
    tracked_new = _git_lines(project_dir, 'ls-files', '-z', '--', new_folder)
    if not tracked_old and not tracked_new:
        raise Refused('{} has neither {}/ nor {}/: it is not a project of the kit.'.format(project_dir, old_folder, new_folder))
    # The migration is made from the last commit. A change not committed under the old folder
    # would be missed, and would later stop the checkout from receiving the migration: refused.
    # Any other one is the user's work in progress: named, and left alone.
    dirty = [line[3:] for line in _git_lines(project_dir, 'status', '--porcelain', '--untracked-files=no')]
    inside = [path for path in dirty if path.strip('"').startswith(old_folder + '/')]
    if inside and not dry_run:
        raise Refused('{} has changes not committed under {}/ ({}): commit or discard them first (the migration is '
                      'made from the last commit).'.format(project_dir, old_folder, ', '.join(inside[:5])))
    if dirty:
        report.add('changes not committed', ', '.join(dirty[:5]) + (' ...' if len(dirty) > 5 else ''),
                   'skipped: {}'.format('under {}/: the migration refuses to start until they are committed'.format(old_folder)
                                        if inside else 'not part of the migration, which is made from the last commit'))
    current = kit.git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd=project_dir).text
    branch = migration_branch(issue)
    base = _default_branch(project_dir) if current in ('HEAD', branch) else current
    untracked = _untracked_entries(project_dir, old_folder)

    if not tracked_old:
        report.add('project', project_dir, ALREADY, 'migrated on ' + current)
        if untracked:
            report.add('move untracked', ', '.join(untracked), 'skipped: ' + STATE_LINE.format(new_folder + '/'))
        return report

    exists = _branch_exists(project_dir, branch)
    if exists and not _tracked_on(project_dir, 'refs/heads/' + branch, old_folder):
        report.add('branch', branch, ALREADY, 'it holds the migration commit')
        migrate_pull_request(report, project_dir, branch, base, issue, open_pr)
        if untracked:
            report.add('move untracked', ', '.join(untracked), 'skipped: ' + STATE_LINE.format(new_folder + '/'))
        return report

    work = None
    if not dry_run:
        temporary = tempfile.mkdtemp(prefix='{}-migrate-'.format(kit.NAME))
        work = os.path.join(temporary, 'work')
    try:
        # 1. The branch, in a temporary worktree.
        if exists:
            report.do('branch', branch, lambda: kit.git(['worktree', 'add', '-q', work, branch], cwd=project_dir) and None,
                      'exists without the migration: continued in a temporary worktree')
        else:
            report.do('branch', branch, lambda: kit.git(['worktree', 'add', '-q', '-b', branch, work, 'HEAD'],
                                                        cwd=project_dir) and None,
                      'from {} ({}), in a temporary worktree'.format(current, base))
        if not dry_run and report.failed():
            return report
        source = project_dir if dry_run else work
        if not dry_run:
            tracked_old = _git_lines(work, 'ls-files', '-z', '--', old_folder)

        # 2. The tracked files of the old folder, with git mv.
        for path in tracked_old:
            target = new_folder + path[len(old_folder):]

            def move(path=path, target=target):
                os.makedirs(os.path.dirname(os.path.join(work, target)), exist_ok=True)
                kit.git(['mv', '--', path, target], cwd=work)
            report.do('move', '{} -> {}'.format(path, target), move, 'git mv')

        # 3. The references in the project's own files.
        moved = {path: new_folder + path[len(old_folder):] for path in tracked_old}
        rewritten = []
        for path in _git_lines(source, 'ls-files', '-z'):
            # In a dry run the files are still under the old folder: read there, name the new path.
            shown = moved.get(path, path) if dry_run else path
            text = rename_rules.read_text_file(os.path.join(source, path))
            if text is None:
                continue
            new, count, undecided = rewrite_text(text)
            if not in_rewrite_scope(shown):
                if count or undecided:
                    report.add('rewrite', shown, 'skipped: not a rules, settings, CI or ignore file: review it by hand')
                continue
            for number, line in undecided:
                report.add('rewrite', '{}:{}'.format(shown, number), 'skipped: undecided, review it by hand', line.strip()[:160])
            if not count:
                continue

            def write(path=path, new=new):
                with open(os.path.join(work, path), 'w', encoding='utf-8', newline='') as stream:
                    stream.write(new)
                kit.git(['add', '--', path], cwd=work)
            rewritten.append(shown)
            report.do('rewrite', shown, write, '{} change{}'.format(count, '' if count == 1 else 's'))

        # 4. One commit.
        title = 'Move the project from {} to {}'.format(kit.OLD_NAME, kit.NAME) + (' (#{})'.format(issue) if issue else '')
        report.do('commit', branch, lambda: kit.git(['commit', '-q', '-m', title, '-m',
                                                     'Prepared by migrate_tgma.py (docs/plugin-updates.md).'],
                                                    cwd=work) and None, title)

        # 5. The pull request, from the worktree.
        migrate_pull_request(report, work or project_dir, branch, base, issue, open_pr)
        if untracked:
            report.add('move untracked', ', '.join(untracked), 'skipped: ' + STATE_LINE.format(new_folder + '/'))
        return report
    finally:
        if work:
            kit.git(['worktree', 'remove', '--force', work], cwd=project_dir, check=False)
            kit.git(['worktree', 'prune'], cwd=project_dir, check=False)
            shutil.rmtree(os.path.dirname(work), ignore_errors=True)


def migrate_pull_request(report, work_dir, branch, base, issue, open_pr):
    if not open_pr:
        report.add('pull request', branch, 'skipped: without --open-pr; push it yourself: git push -u origin {}, then '
                                           'gh pr create --base {} --head {}'.format(branch, base, branch))
        return
    if branch == base:
        report.add('pull request', branch, 'skipped: the branch is the base branch: never pushed')
        return
    if not report.dry_run:
        known = kit.run(['gh', 'pr', 'list', '--head', branch, '--state', 'open', '--json', 'url', '--jq', '.[].url'],
                        cwd=work_dir)
        if known.ok and known.text:
            report.add('pull request', branch, ALREADY, known.text.splitlines()[0])
            return
    title = 'Move the project from {} to {}'.format(kit.OLD_NAME, kit.NAME)
    body = ('Moves `.{0}/` to `.{1}/` and rewrites the references to the kit in the rules, settings, CI and ignore '
            'files (prepared by `migrate_tgma.py`, see the kit\'s docs/plugin-updates.md).').format(kit.OLD_NAME, kit.NAME)
    if issue:
        body += '\n\nCloses #{}'.format(issue)

    def open_it():
        kit.git(['push', '-u', 'origin', 'refs/heads/{0}:refs/heads/{0}'.format(branch)], cwd=work_dir)
        return kit.run(['gh', 'pr', 'create', '--base', base, '--head', branch, '--title', title, '--body', body],
                       cwd=work_dir, check=True).text
    report.do('pull request', '{} -> {}'.format(branch, base), open_it, 'push the branch, gh pr create')


# ---------------------------------------------------------------- command

def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--machine', action='store_true')
    mode.add_argument('--project-dir')
    parser.add_argument('--issue', type=int)
    parser.add_argument('--open-pr', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--json', action='store_true')
    options = parser.parse_args(argv)
    if kit.OLD_NAME == kit.NAME:
        print('The kit has no former name: nothing to migrate.')
        return 0
    try:
        if options.machine:
            report = migrate_machine(options.dry_run)
        else:
            report = migrate_project(options.project_dir, options.issue, options.open_pr, options.dry_run)
    except kit.KitError as error:
        if options.json:
            print(kit.to_json({'refused': str(error)}))
        else:
            print('Refused: {}'.format(error), file=sys.stderr)
        return 2
    if options.json:
        print(kit.to_json(report.document()))
    else:
        for line in report.lines():
            print(line)
    return 1 if report.failed() else 0


if __name__ == '__main__':
    sys.exit(main())
