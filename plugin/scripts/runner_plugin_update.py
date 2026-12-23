"""Moves a project that runs from an installed copy of the tgma plugin to the newest release:
the plugin, the tray with its logon entry, and the runner's schedule.

The schedule and the logon entry name the versioned folder of the copy
(<Claude folder>/plugins/cache/<marketplace>/tgma/<version>/scripts), so a newer copy alone
changes nothing for them. A session runs this command once the human said yes (the present
skill): the runner never does. A schedule that starts a checkout (the kit itself, a test bed
with pluginDir) has nothing to update. See docs/runner/updates.md#plugin-update.

  --project-dir  Root of the project's main checkout.
  --check        Only refresh the marketplace and say whether a newer release exists.

Exit code: 0 = done or nothing to do, 1 = something failed (printed). A move that failed
midway stays recorded in .tgma/state/plugin-update.json, and the next call finishes it.
"""
import kit

import argparse
import os
import re
import subprocess
import sys
import time

import process_plugins
import project_registry
import ps_compat
import register_runner
import start_tray
import tray

CLAUDE_TIMEOUT_SECONDS = 300  # one claude plugin command, which fetches the marketplace
TRAY_QUIT_SECONDS = 30  # the old tray reads its quit marker every few seconds
VERSION_MAX_LENGTH = 32
# 1.2.3, 1.0.0-rc.1: the suffix is one word, then numbers, so that it cannot hold a sentence.
VERSION_PATTERN = re.compile(r'[0-9]+(\.[0-9]+)*(-[0-9A-Za-z]+(\.[0-9]+)*)?')


def _sleep(seconds):
    """The wait for the old tray to quit. Tests replace it."""
    time.sleep(seconds)


def _checked_version(version, source):
    """'version' when it looks like one, else an error that names only its 'source': the text
    comes from the marketplace's publisher and is printed into a session, before the human
    agreed to anything."""
    if not isinstance(version, str) or len(version) > VERSION_MAX_LENGTH or not VERSION_PATTERN.fullmatch(version):
        raise kit.KitError('{} is not a valid version (its text is not shown)'.format(source))
    return version


def get_cache_install(scripts_dir):
    """{'claude_folder', 'marketplace', 'version'} when 'scripts_dir' is
    <Claude folder>/plugins/cache/<marketplace>/tgma/<version>/scripts, else None (a checkout).
    Raises when <version> does not look like one."""
    parts = []
    path = os.path.abspath(scripts_dir)
    for _ in range(6):
        parts.append(os.path.basename(path))
        path = os.path.dirname(path)
    scripts, version, plugin, marketplace, cache, plugins = parts
    if [os.path.normcase(part) for part in (scripts, plugin, cache, plugins)] != ['scripts', kit.NAME, 'cache', 'plugins']:
        return None
    return {'claude_folder': path, 'marketplace': marketplace,
            'version': _checked_version(version, "the folder name of the runner's installed copy")}


def _version_key(version):
    """Sorts versions; a pre-release (1.0.0-rc.1) comes before its release."""
    core, _, suffix = version.partition('-')
    return [int(number) for number in re.findall(r'\d+', core)], not suffix, [int(number) for number in re.findall(r'\d+', suffix)]


def _record_path(project_dir):
    return kit.project_path(project_dir, 'state', 'plugin-update.json')


def _read_move(project_dir):
    """The unfinished move, {'from': version left, 'tray': True when the tray ran before it},
    or None."""
    move = kit.read_json(_record_path(project_dir))
    return move if isinstance(move, dict) and isinstance(move.get('from'), str) else None


def get_profile(project_dir, install):
    """The CLAUDE_CONFIG_DIR of the project: the recorded one, else the Claude folder that
    holds the runner's copy; None for the default folder, which needs no variable (set, it
    would move ~/.claude.json into the folder). Never the one of the calling session."""
    recorded = project_registry.get_project_profile(project_dir)
    if recorded:
        return os.path.abspath(recorded)
    if process_plugins.same_path(install['claude_folder'], os.path.join(kit.user_home(), '.claude')):
        return None
    return install['claude_folder']


def _environment(profile):
    env = {name: value for name, value in os.environ.items() if name != 'CLAUDE_CONFIG_DIR'}
    if profile:
        env['CLAUDE_CONFIG_DIR'] = profile
    return env


def _claude(arguments, env, project_dir):
    res = kit.run(['claude', 'plugin'] + arguments, cwd=project_dir, timeout=CLAUDE_TIMEOUT_SECONDS, env=env)
    if res.code != 0:
        detail = re.sub(r'\s+', ' ', '{} {}'.format(res.err, res.out)).strip()
        raise kit.KitError('claude plugin {} failed with exit code {}{}'.format(
            ' '.join(arguments), res.code, ': ' + detail if detail else ''))


def get_newest_version(claude_folder, marketplace):
    """The version of the plugin in Claude Code's copy of the marketplace: the one of its
    plugin.json, else of its marketplace entry."""
    known = kit.read_json(os.path.join(claude_folder, 'plugins', 'known_marketplaces.json'), {})
    entry = known.get(marketplace) if isinstance(known, dict) else None
    folder = entry.get('installLocation') if isinstance(entry, dict) else None
    folder = folder or os.path.join(claude_folder, 'plugins', 'marketplaces', marketplace)
    document = kit.read_json(os.path.join(folder, '.claude-plugin', 'marketplace.json'), {})
    for plugin in document.get('plugins') or []:
        if plugin.get('name') != kit.NAME:
            continue
        source = plugin.get('source')
        manifest = {}
        if isinstance(source, str):
            manifest = kit.read_json(os.path.join(folder, source, '.claude-plugin', 'plugin.json'), {})
        version = manifest.get('version') or plugin.get('version')
        if version:
            return _checked_version(version, 'the version of {} in the marketplace {}'.format(kit.NAME, marketplace))
    raise kit.KitError('no version of {} found in the marketplace {} ({})'.format(kit.NAME, marketplace, folder))


def get_serving_entry(claude_folder, plugin_id, project_dir):
    """(scope, install folder) of the installed plugin's entry that serves the project: its
    project or local entry first, then the user's; None when there is none on disk."""
    document = kit.read_json(os.path.join(claude_folder, 'plugins', 'installed_plugins.json'), {})
    plugins = document.get('plugins') if isinstance(document, dict) else None
    folder = process_plugins.install_folder(plugin_id, project_dir, plugins)
    if not folder:
        return None
    for entry in plugins[plugin_id]:
        if isinstance(entry, dict) and process_plugins.same_path(entry.get('installPath'), folder):
            return entry.get('scope'), folder
    return None


def _stop_tray(project_dir):
    """Asks the running tray to quit (its quit marker) and waits for it."""
    with open(tray.quit_marker(project_dir), 'w', encoding='utf-8'):
        pass
    for _ in range(TRAY_QUIT_SECONDS):
        _sleep(1)
        if not start_tray.test_tray_running(project_dir):
            return
    raise kit.KitError('the tray did not quit within {} seconds'.format(TRAY_QUIT_SECONDS))


def move_to(folder, project_dir, interval, tray_ran, env):
    """Restarts the tray from the scripts of the plugin in 'folder' (when it runs, or
    'tray_ran' before an earlier try stopped it), writes its logon entry again when it has
    one, and registers the schedule again with them, at the same interval. A runner pass in
    progress goes on: registering stops no pass, and its scripts stay in their own folder."""
    scripts = os.path.join(folder, 'scripts')
    at_logon = os.path.isfile(start_tray.get_logon_path(project_dir))
    if start_tray.test_tray_running(project_dir):
        _stop_tray(project_dir)
    if at_logon or tray_ran:
        kit.run([sys.executable, os.path.join(scripts, 'start_tray.py'), '--project-dir', project_dir]
                + (['--at-logon'] if at_logon else []), check=True, env=env)
    kit.run([sys.executable, os.path.join(scripts, 'register_runner.py'), '--project-dir', project_dir,
             '--interval-minutes', str(interval)], check=True, env=env)


def update_plugin(project_dir, check=False):
    """Updates the plugin and moves the project to it, or with 'check' only looks. Returns the
    line to show, and raises when something failed."""
    plugin_dir = kit.read_config(project_dir).get('pluginDir')
    if plugin_dir:
        return 'Nothing to update: the project loads the plugin from a checkout (pluginDir: {}).'.format(plugin_dir)
    schedule = register_runner.get_schedule(project_dir)
    if not schedule:
        return 'Nothing to update: the project has no runner schedule.'
    install = get_cache_install(os.path.dirname(schedule['runner']))
    if not install:
        return 'Nothing to update: the runner starts from a checkout, not from an installed copy ({}).'.format(schedule['runner'])
    move = _read_move(project_dir)
    state = project_registry.get_runner_schedule(project_dir)
    # Registering would turn it on again. After a failed move, it may be off because of that move.
    if not move and state['registered'] and not state['active']:
        return 'Nothing to update: the runner schedule is turned off.'

    current = install['version']
    marketplace = install['marketplace']
    profile = get_profile(project_dir, install)
    claude_folder = profile or install['claude_folder']
    env = _environment(profile)
    _claude(['marketplace', 'update', marketplace], env, project_dir)
    newest = get_newest_version(claude_folder, marketplace)
    if not move and _version_key(newest) <= _version_key(current):
        return 'Nothing to update: the runner uses an installed copy of the newest release ({}).'.format(current)
    if check:
        if move:
            return 'Unfinished update: {} -> {}. The runner uses an installed copy ({}).'.format(move['from'], newest, current)
        return 'Newer release: {} -> {}. The runner uses an installed copy.'.format(current, newest)

    plugin_id = '{}@{}'.format(kit.NAME, marketplace)
    serving = get_serving_entry(claude_folder, plugin_id, project_dir)
    _claude(['update', plugin_id, '--scope', (serving and serving[0]) or 'user'], env, project_dir)
    serving = get_serving_entry(claude_folder, plugin_id, project_dir)
    new = _checked_version(os.path.basename(os.path.normpath(serving[1])), 'the folder name of the updated copy') if serving else 'none'
    if not serving or _version_key(new) < _version_key(newest):
        raise kit.KitError('Claude Code did not install {} (installed for this project: {})'.format(newest, new))
    move = {'from': move['from'] if move else current,
            'tray': bool(move and move.get('tray')) or start_tray.test_tray_running(project_dir)}
    kit.write_json_atomic(_record_path(project_dir), move)
    move_to(serving[1], project_dir, schedule['interval'], move['tray'], env)
    os.remove(_record_path(project_dir))
    return 'Plugin updated: {} -> {}'.format(move['from'], new)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--check', action='store_true')
    options = parser.parse_args(argv)
    try:
        print(update_plugin(ps_compat.resolve_path(options.project_dir), options.check))
    except (kit.KitError, OSError, subprocess.TimeoutExpired) as error:
        print('Could not {} the tgma plugin: {}'.format('check' if options.check else 'update', error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
