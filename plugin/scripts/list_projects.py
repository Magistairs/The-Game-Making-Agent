"""Lists the tgma projects of this user and whether the runner handles each, or edits the
registry (~/.tgma/projects.json).

Projects come from the registry only; the disk is never scanned. For each: runner
registered (Windows scheduled task, systemd user timer or launchd job), timer active, paused, last
run and its outcome, next run.

--json        Print the list as JSON.
--add DIR     Add this project folder to the registry and record the CLAUDE_CONFIG_DIR this
              command runs under, or none (used by /tgma:onboard). With one, also print the
              command that opens a Claude session with it.
--remove DIR  Remove this project folder from the registry. When a runner schedule is still
              registered for it, also print the command that removes it.
"""
import kit

import argparse
import os
import sys

import project_registry
import register_runner


def _schedule_left(folder):
    """The lines that say the runner schedule of a removed project is still registered."""
    try:
        schedule = register_runner.get_schedule(folder)
        if schedule is None:
            return []
        # A schedule of the same name may run another folder, such as the one this moved to.
        if schedule['project'] and not project_registry.test_same_path(
                project_registry.convert_to_registry_path(schedule['project']), folder):
            return []
        state = 'is still registered'
    except kit.KitError:
        state = 'may still be registered (it could not be read)'
    command = kit.script_command_text('register_runner', '--project-dir', folder, '--unregister')
    return ['Its runner schedule {}. Remove it with: {}'.format(state, command)]


def _round_trip(moment):
    """A local time as .NET's round-trip format writes it: 2026-12-10T19:48:00.0000000+01:00."""
    if moment.tzinfo is None:
        moment = moment.astimezone()
    offset = moment.strftime('%z')
    return '{}.{:06d}0{}:{}'.format(moment.strftime('%Y-%m-%dT%H:%M:%S'), moment.microsecond,
                                    offset[:3], offset[3:5])


def list_projects(json=False, add=None, remove=None):
    """The lines that the command prints."""
    if add:
        project_registry.add_tgma_project(add)
        project_registry.set_project_profile(add, os.environ.get('CLAUDE_CONFIG_DIR'))
        lines = ['Registered project {}'.format(project_registry.convert_to_registry_path(add))]
        session_line = project_registry.format_session_line(add)
        return lines + [session_line] if session_line else lines
    if remove:
        project_registry.remove_tgma_project(remove)
        folder = project_registry.convert_to_registry_path(remove)
        return ['Unregistered project {}'.format(folder)] + _schedule_left(folder)

    projects = project_registry.get_all_project_info()
    if json:
        rows = []
        for project in projects:
            rows.append({
                'name': project['name'], 'path': project['path'], 'exists': project['exists'],
                'registered': project['registered'], 'active': project['active'],
                'paused': project['paused'], 'lastRun': project['last_run'],
                'lastOutcome': project['last_outcome'],
                'next': _round_trip(project['next']) if project['next'] else '',
                'line': project_registry.format_project_line(project),
            })
        return [kit.to_json(rows, None)]
    if not projects:
        return ['No project registered.']
    lines = []
    for project in projects:
        if project['last_run']:
            last = 'last run {}: {}'.format(project['last_run'], project['last_outcome'])
        else:
            last = 'never run'
        lines.append('{} - {} ({}) [{}]'.format(
            project_registry.format_project_line(project), last, project['path'],
            'tgma project' if project['exists'] else 'not found'))
    return lines


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--add')
    parser.add_argument('--remove')
    options = parser.parse_args(argv)
    for line in list_projects(options.json, options.add, options.remove):
        print(line)
    return 0


if __name__ == '__main__':
    sys.exit(main())
