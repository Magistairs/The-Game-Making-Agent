"""Prints the project folders a present, pr-review or triage session covers, one per line.

    python3 project_scope.py --session-dir <dir>

The opened project's main checkout, else the enabled main checkouts directly in the session folder.
plugin/config/session-scope.md says how the skills use it.

--session-dir: the folder the session started in.
"""
import argparse
import os
import re
import sys

import kit


def get_main_checkout(folder):
    """The runner's state and task belong to the main checkout, even in another worktree."""
    if not os.path.isfile(os.path.join(folder, '.git')):
        return folder
    try:
        lines = kit.run(['git', '-C', folder, 'worktree', 'list', '--porcelain']).lines
        match = re.search(r'^worktree (.+)$', lines[0] if lines else '', re.IGNORECASE)
        if match:
            main_checkout = os.path.abspath(match.group(1))
            if os.path.isfile(kit.config_path(main_checkout)):
                return main_checkout
    except Exception:
        pass
    return folder


def project_scope(session_dir):
    """The absolute project folders of a session started in session_dir."""
    folder = os.path.abspath(session_dir)
    if os.path.isfile(kit.config_path(folder)):
        return [get_main_checkout(folder)]
    subfolders = [os.path.join(folder, name) for name in sorted(os.listdir(folder))]
    # Do not follow a sibling worktree outside the user's chosen folder or list a game twice.
    return [path for path in subfolders if os.path.isfile(kit.config_path(path))
            and not kit.disabled_markers(kit.state_dir(path)) and get_main_checkout(path) == path]


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Prints the project folders a session covers.')
    parser.add_argument('--session-dir', required=True)
    options = parser.parse_args(argv)
    projects = project_scope(options.session_dir)
    if not projects:
        print('No enabled tgma project in {}: start the session in a project folder or in the folder that '
              'holds the projects.'.format(os.path.abspath(options.session_dir)), file=sys.stderr)
        return 1
    for project in projects:
        print(project)
    return 0


if __name__ == '__main__':
    sys.exit(main())
