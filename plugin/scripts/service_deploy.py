"""Runs the deploy command of an online service and records the deploy, so that present_brief.py
can list the services that changed on the base branch since (used by the tgma:present skill).

    python3 service_deploy.py [--project-dir <dir>] --service <folder> -- <deploy command>

The command runs in the service folder. When it exits with 0, a stamp is written to
.tgma/state/deploys/: the service, the commit deployed (HEAD) and the time. When it fails,
nothing is written. A service folder with uncommitted changes is refused: no commit would
describe what was deployed.

--project-dir: root of the project (its main checkout, which holds the stamps).
--service: the service folder, relative to the project.
"""
import kit

import argparse
import os
import posixpath
import re
import shutil
import sys
import urllib.parse

# A folder with one of these files is a service, even before its first stamp. A service of
# another kind is tracked from its first stamp on.
MANIFESTS = ('wrangler.toml', 'wrangler.json', 'wrangler.jsonc')
# In the wrangler.toml of the kit's telemetry template until it is set up: nothing to deploy.
PLACEHOLDER = 'paste-the-id-printed-by-d1-create'

_COMMIT = re.compile(r'\A[0-9a-f]{40,64}\Z')


def _stamps_dir(project_dir):
    return kit.project_path(project_dir, 'state', 'deploys')


def _pathspec(service):
    return ':(literal)' + service


def run_deploy(project_dir, service, command, on_line=print):
    """Runs the deploy command in the service folder and writes the stamp, which is returned."""
    service = posixpath.normpath(service.replace('\\', '/'))
    folder = os.path.join(project_dir, service)
    if service.startswith(('/', '..')) or os.path.isabs(service) or not os.path.isdir(folder):
        raise kit.KitError("'{}' is not a folder of the project.".format(service))
    if kit.git(['status', '--porcelain', '--untracked-files=no', '--', _pathspec(service)], cwd=project_dir).text:
        raise kit.KitError("'{}' has uncommitted changes: commit them first. Nothing was deployed.".format(service))
    commit = kit.git(['rev-parse', 'HEAD'], cwd=project_dir).text
    # On Windows, npx is npx.cmd: only its full path starts without a shell.
    result = kit.run([shutil.which(command[0]) or command[0]] + command[1:], cwd=folder, on_line=on_line)
    if not result.ok:
        raise kit.KitError('The deploy failed with exit code {}: no stamp written. {}'.format(result.code, result.err.strip()))
    stamp = {'service': service, 'commit': commit, 'time': kit.format_time()}
    kit.write_json_atomic(os.path.join(_stamps_dir(project_dir), urllib.parse.quote(service, safe='') + '.json'), stamp)
    return stamp


def _read_stamps(project_dir):
    """The valid stamps, by service."""
    folder = _stamps_dir(project_dir)
    stamps = {}
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        stamp = kit.read_json(os.path.join(folder, name))
        if isinstance(stamp, dict) and isinstance(stamp.get('service'), str) and _COMMIT.match(str(stamp.get('commit'))):
            stamps[stamp['service']] = stamp
    return stamps


def get_awaiting(project_dir):
    """(service, its last stamp or None) for each service of the base branch, as last fetched,
    whose folder differs from the commit of its last stamp, Markdown files aside, or that has no
    stamp."""
    base = kit.read_config(project_dir).get('baseBranch') or 'main'
    for ref in ('origin/' + base, base):
        tree = kit.git(['ls-tree', '-r', '-z', '--name-only', ref], cwd=project_dir, check=False)
        if tree.ok:
            break
    else:
        return []
    files = tree.out.split('\0')
    stamps = _read_stamps(project_dir)
    services = {service for service in stamps
                if service == '.' or any(file.startswith(service + '/') for file in files)}
    for file in files:
        service = posixpath.dirname(file) or '.'
        if posixpath.basename(file) in MANIFESTS and service not in services:
            if PLACEHOLDER not in kit.git(['show', '{}:{}'.format(ref, file)], cwd=project_dir, check=False).out:
                services.add(service)
    # The content is compared, not the dates: a squash merge of what was deployed is no change.
    # A commit the clone does not have makes git fail, which counts as a change.
    return [(service, stamps.get(service)) for service in sorted(services)
            if service not in stamps
            or not kit.git(['diff', '--quiet', stamps[service]['commit'], ref, '--', _pathspec(service),
                            ':(exclude)*.md'], cwd=project_dir, check=False).ok]


def main(argv=None):
    kit.utf8_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    split = argv.index('--') if '--' in argv else len(argv)
    command = argv[split + 1:]
    parser = argparse.ArgumentParser(description='Runs the deploy command of a service and records the deploy.',
                                     usage='%(prog)s [--project-dir DIR] --service FOLDER -- COMMAND...')
    parser.add_argument('--project-dir', default='.')
    parser.add_argument('--service', required=True, help='The service folder, relative to the project.')
    options = parser.parse_args(argv[:split])
    if not command:
        parser.error('the deploy command is missing after --')
    try:
        stamp = run_deploy(os.path.abspath(options.project_dir), options.service, command)
    except kit.KitError as error:
        print(error, file=sys.stderr)
        return 1
    print('Deploy of {service} recorded (commit {commit}).'.format(**stamp))
    return 0


if __name__ == '__main__':
    sys.exit(main())
