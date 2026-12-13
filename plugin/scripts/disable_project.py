"""Disables a tgma project: removes its scheduled tasks, its entry in the projects registry
and its tray logon entry, and writes .tgma/state/disabled.json. Nothing on GitHub and no
tracked file changes.

The runner treats disabled.json like the pause flag (runner_status.test_paused): a running
ticket finishes, then the runner stops. The file is written first, so that a runner that
starts meanwhile does nothing. Registering the runner again (register_runner.py, or
/tgma:onboard) deletes disabled.json. See docs/runner.md#disable.

  --project-dir  Root of the project's main checkout.
"""
import kit

import argparse
import datetime
import os
import sys

import ps_compat
import register_runner
import start_tray


def disable(project_dir):
    """Disables the project. 'project_dir' is absolute."""
    path = kit.disabled_file(project_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = kit.to_json({'disabledAt': datetime.datetime.now().strftime('%Y-%m-%d')}, None)
    with open(path, 'w', encoding='utf-8', newline='') as stream:
        stream.write(text)
    # Before the scheduled tasks: when their removal fails, the tray still does not reopen.
    for line in start_tray.remove_logon_entries(project_dir):
        print(line)
    # Every scheduled task of the project and its registry entry.
    register_runner.register(project_dir, unregister=True)
    print("Disabled '{}'. Re-enable it with /tgma:onboard in that folder.".format(project_dir))


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Disables a tgma project.')
    parser.add_argument('--project-dir', required=True)
    options = parser.parse_args(argv)
    try:
        disable(ps_compat.resolve_path(options.project_dir))
    except (OSError, kit.KitError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
