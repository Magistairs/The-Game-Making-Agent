"""Prints the project folders a present, pr-review or triage session covers, one per line.

    python3 project_scope.py --session-dir <dir>

The session folder itself when it is a tgma project, else every tgma project directly in it.
plugin/config/session-scope.md says how the skills use it.

--session-dir: the folder the session started in.
"""
import argparse
import os
import sys

import kit


def project_scope(session_dir):
    """The absolute project folders of a session started in session_dir."""
    folder = os.path.abspath(session_dir)
    if os.path.isfile(kit.config_path(folder)):
        return [folder]
    subfolders = [os.path.join(folder, name) for name in sorted(os.listdir(folder))]
    return [path for path in subfolders if os.path.isfile(kit.config_path(path))]


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Prints the project folders a session covers.')
    parser.add_argument('--session-dir', required=True)
    options = parser.parse_args(argv)
    projects = project_scope(options.session_dir)
    if not projects:
        print('No tgma project in {}: start the session in a project folder or in the folder that '
              'holds the projects.'.format(os.path.abspath(options.session_dir)), file=sys.stderr)
        return 1
    for project in projects:
        print(project)
    return 0


if __name__ == '__main__':
    sys.exit(main())
