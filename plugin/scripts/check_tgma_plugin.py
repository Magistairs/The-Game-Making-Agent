"""Checks whether the tgma plugin is installed for a given folder.

Reads the list of the active Claude profile (CLAUDE_CONFIG_DIR, else ~/.claude). Prints
'installed' if the plugin is installed at user scope or for the folder, 'none' if not.
It does not read `enabledPlugins`: an installed plugin may be disabled.

    python3 plugin/scripts/check_tgma_plugin.py --folder <path>

Exit code: 0 = success (prints 'installed' or 'none'), 7 = error.
"""
import kit

import argparse
import os
import sys

import project_registry


def check_plugin_installed(folder, profile=None):
    """'installed' or 'none' for kit.NAME in the folder, in the Claude profile folder
    'profile' (the active one by default).

    An entry counts if its scope is 'user', or its projectPath is the folder.
    """
    folder = os.path.normpath(folder)
    path = os.path.join(profile, 'plugins', 'installed_plugins.json') if profile else kit.installed_plugins_path()
    if os.path.isfile(path):
        data = kit.read_json(path)
        for entry in kit.plugin_entries(data, kit.NAME):
            scope = entry.get('scope') or 'user'
            if scope == 'user':
                return 'installed'
            project_path = entry.get('projectPath')
            if project_path and kit.same_path(project_path, folder):
                return 'installed'

    return 'none'


def get_profile_warning(project_dir):
    """The line the tray and the runner show at their start when the Claude profile recorded
    for the project does not have tgma, with the command that installs it; '' otherwise. A
    Windows balloon cuts a text at 255 characters: keep it short."""
    profile = project_registry.get_project_profile(project_dir)
    if not profile or check_plugin_installed(project_dir, profile) == 'installed':
        return ''
    commands = ['claude plugin install {}@{}'.format(kit.NAME, kit.MARKETPLACE)]
    # Only when the profile lacks the marketplace: one of the same name may be a local folder.
    marketplaces = kit.read_json(os.path.join(profile, 'plugins', 'known_marketplaces.json'))
    if not isinstance(marketplaces, dict) or kit.MARKETPLACE not in marketplaces:
        commands.insert(0, 'claude plugin marketplace add {}'.format(kit.MARKETPLACE_REPOSITORY))
    return "This project's Claude profile lacks tgma. Run: {}".format(
        project_registry.format_profile_command(profile, commands))


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--folder', required=True, help='Folder to check')
    arguments = parser.parse_args(argv)

    folder = os.path.abspath(arguments.folder)
    if not os.path.isdir(folder):
        print('Folder does not exist: {}'.format(folder), file=sys.stderr)
        return 7

    status = check_plugin_installed(folder)

    # Print the status and exit 0
    print(status)
    return 0


if __name__ == '__main__':
    sys.exit(main())
