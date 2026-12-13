"""Creates or updates the workflow labels on a GitHub repository.

Reads ../config/labels.json and runs `gh label create --force` for each label, so running
it again updates colors and descriptions. Requires an authenticated gh CLI.

    python3 plugin/scripts/setup_labels.py [--repo owner/name]

--repo defaults to the repository of the current directory.
"""
import kit

import argparse
import os
import shutil
import sys


def setup_labels(repo=None):
    """Creates or updates every label and returns how many there are. gh missing, or a
    label that gh refuses, is a kit.KitError (after the other labels were tried)."""
    if not shutil.which('gh'):
        raise kit.KitError('GitHub CLI (gh) not found. Install it: winget install GitHub.cli')

    labels = kit.read_json(os.path.join(kit.PLUGIN_ROOT, 'config', 'labels.json'))
    repo_arguments = ['--repo', repo] if repo else []

    failed = 0
    for label in labels:
        result = kit.run(['gh', 'label', 'create', label['name'], '--color', label['color'],
                          '--description', label['description'], '--force'] + repo_arguments)
        sys.stdout.write(result.out)
        sys.stderr.write(result.err)
        if not result.ok:
            print('WARNING: Failed: %s' % label['name'], file=sys.stderr)
            failed += 1

    if failed > 0:
        raise kit.KitError('%d label(s) failed.' % failed)
    return len(labels)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Creates or updates the workflow labels on a GitHub repository.')
    parser.add_argument('--repo', help='owner/name. Defaults to the repository of the current directory.')
    arguments = parser.parse_args(argv)
    try:
        count = setup_labels(arguments.repo)
    except kit.KitError as error:
        print(error, file=sys.stderr)
        return 1
    print('%d labels created or updated.' % count)
    return 0


if __name__ == '__main__':
    sys.exit(main())
