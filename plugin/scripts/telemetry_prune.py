"""Deletes the telemetry session files of a project that are older than 90 days.

Run by the runner at its start. Skip linked directories.

  --project-dir  The project root.
"""
import kit

import argparse
import datetime
import os
import sys

import telemetry_summary


def prune(project_dir):
    root = kit.project_path(project_dir, 'state', 'telemetry')
    if kit.is_link(root):
        return
    old = telemetry_summary.local_now() - datetime.timedelta(days=90)
    for folder in ('sessions', 'headless/sessions'):
        if folder.startswith('headless/') and kit.is_link(os.path.join(root, 'headless')):
            continue
        directory = os.path.join(root, *folder.split('/'))
        for path, modified in telemetry_summary.get_files(directory):
            if not modified < old:
                continue
            # One file that cannot be deleted must not keep the others.
            try:
                os.remove(path)
            except OSError as error:
                print('WARNING: Could not delete {}: {}'.format(path, error), file=sys.stderr)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Deletes the telemetry session files older than 90 days.')
    parser.add_argument('--project-dir', required=True)
    options = parser.parse_args(argv)
    prune(options.project_dir)
    return 0


if __name__ == '__main__':
    sys.exit(main())
