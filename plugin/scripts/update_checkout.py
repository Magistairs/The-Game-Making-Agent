"""Fast-forwards the main checkout of each project to origin/<baseBranch>, for present.

    python3 update_checkout.py --projects <dir> [<dir> ...]

Prints one line per project left as it is, with the reason: selfUpdate off, not on
baseBranch, uncommitted changes to tracked files, commits that origin does not have, its Play
game running, or a git command that failed. Never stashes, resets or switches branch.
The kit's own repository is left to the runner's self update (runner_self_update.py), which checks
what it lets in.

--projects: the project folders of the session scope (project_scope.py).
"""
import kit

import argparse
import os
import sys

import play_base


def _git(project_dir, *arguments):
    return kit.git(list(arguments), cwd=project_dir, check=False)


def _update(project_dir):
    # Strict when the file is there: an unreadable one may hold "selfUpdate": false.
    config = kit.read_config(project_dir, strict=os.path.isfile(kit.config_path(project_dir)))
    # As for the runner's self update: on only when unset or true.
    if config.get('selfUpdate', True) is not True:
        return 'selfUpdate is off in .tgma/config.json'
    base = config.get('baseBranch') or 'main'
    head = _git(project_dir, 'rev-parse', '--abbrev-ref', 'HEAD')
    if not head.ok:
        return 'not a git checkout'
    if head.out.strip() != base:
        return "on '{}', not '{}'".format(head.out.strip(), base)
    # Submodules ignored: a fast-forward moves a pin but not its checkout, which would then read
    # as a change of the user and block every later update.
    status = _git(project_dir, 'status', '--porcelain', '--untracked-files=no', '--ignore-submodules=all')
    if not status.ok:
        return 'git status failed: ' + status.err
    if status.out.strip():
        return 'uncommitted changes'
    if play_base.get_running(project_dir):
        return 'its Play game is running'
    remote = 'refs/remotes/origin/' + base
    fetched = _git(project_dir, 'fetch', '--quiet', '--no-recurse-submodules', 'origin',
                   '+refs/heads/{}:{}'.format(base, remote))
    if not fetched.ok:
        return 'fetch failed: ' + fetched.err
    if _git(project_dir, 'merge-base', '--is-ancestor', 'HEAD', remote).code == 1:
        return 'cannot fast-forward: it has commits that origin/{} does not'.format(base)
    # No autostash, whatever the user's config says: its re-apply can leave conflicts.
    merged = _git(project_dir, '-c', 'merge.autostash=false', 'merge', '--ff-only', '--quiet', remote)
    if not merged.ok:
        return 'cannot fast-forward: ' + merged.err
    return ''


def update(project_dir):
    """Why the checkout was not updated, on one line, or '' when it is up to date (or is the
    kit's own repository)."""
    try:
        if kit.is_kit_repository(project_dir):
            return ''
        reason = _update(project_dir)
    except Exception as error:
        reason = str(error)
    return ' '.join(reason.split())[:300]


def format_skip(project_dir, reason):
    return 'Checkout not updated: {}: {}'.format(os.path.basename(project_dir.rstrip('\\/')), reason)


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Fast-forwards the main checkout of each project.')
    parser.add_argument('--projects', nargs='+', required=True)
    options = parser.parse_args(argv)
    for project in options.projects:
        project = os.path.abspath(project)
        reason = update(project)
        if reason:
            print(format_skip(project, reason))
    return 0


if __name__ == '__main__':
    sys.exit(main())
