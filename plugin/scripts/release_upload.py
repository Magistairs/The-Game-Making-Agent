"""Pre-flight and publish command of one release target (used by the tgma:release skill).

Checks that the tool of the target is on PATH and logged in, then PRINTS the command that
publishes. It never runs the publish command. It installs nothing and stores no credential
(login is the human's job: `butler login`, `gh auth login`, `steamcmd +login <user>`).
Targets: web (GitHub Pages, commits the built files on no local branch), itch (butler), steam
(SteamPipe, writes the build scripts).

    python3 plugin/scripts/release_upload.py --target web --path build

--target      web, itch or steam.
--path        The folder of the build to upload.
--branch      web: the branch served by GitHub Pages (gh-pages by default).
--project, --channel, --version
              itch: user/game, the channel (for example html5, windows) and the version.
--app-id, --depot-id, --user, --script-dir
              steam: Steamworks ids, the Steam account that uploads, the folder of the
              generated scripts.
"""
import kit

import argparse
import os
import re
import shutil
import sys
import tempfile

TARGETS = ('web', 'itch', 'steam')


def stop_upload(target, message):
    raise kit.KitError('release-upload (%s): %s' % (target, message))


def assert_tool(target, name, hint):
    if not shutil.which(name):
        stop_upload(target, "'%s' is not on PATH. Install it yourself (%s); this script installs nothing." % (name, hint))


def assert_param(target, name, value):
    if not value:
        stop_upload(target, '-%s is required.' % name)


def assert_format(target, name, value, pattern):
    if value and not re.search(pattern, value):
        stop_upload(target, "-%s '%s' has an invalid format (expected %s)." % (name, value, pattern))


def _resolve(path):
    """The absolute path, as Resolve-Path gave it: a separator at the end stays."""
    resolved = os.path.abspath(path)
    if path.endswith(('/', os.sep)) and not resolved.endswith(os.sep):
        resolved += os.sep
    return resolved


def _ascii(text):
    """The bytes of a file written with the ASCII encoding of .NET: '?' for any other
    character (two for one outside the basic plane), and the line end of the system last."""
    text = ''.join(c if ord(c) < 128 else ('?' if ord(c) < 0x10000 else '??') for c in text)
    return (text + os.linesep).encode('ascii')


def commit_build(target, path, branch):
    """Commits the files of a web build, git-ignored ones included, on top of the published
    branch and returns the commit id. The commit is on no local branch, the index and the
    working tree stay as they are, and nothing is sent."""
    if not os.listdir(path):
        stop_upload(target, "build folder '%s' is empty." % path)
    ref = 'refs/heads/' + branch
    # Lines: 'ref: refs/heads/main<tab>HEAD', then '<id><tab><name>' for each one that exists.
    remote = [line.split('\t') for line in kit.git(['ls-remote', '--symref', 'origin', 'HEAD', ref]).lines]
    base = kit.read_config(kit.git(['rev-parse', '--show-toplevel']).text).get('baseBranch') or 'main'
    if branch == base or ['ref: ' + ref, 'HEAD'] in remote:
        stop_upload(target, "'%s' is a development branch: the build would replace its files." % branch)
    parents = [line[0] for line in remote if line[1:] == [ref]]
    if parents:
        kit.git(['fetch', '--no-tags', 'origin', ref])
    git_dir = kit.git(['rev-parse', '--absolute-git-dir']).text
    with tempfile.TemporaryDirectory() as folder:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(folder, 'index'))
        # autocrlf off: the files are published byte for byte.
        git = ['git', '--git-dir', git_dir, '--work-tree', os.path.abspath(path), '-c', 'core.autocrlf=false']
        kit.run(git + ['add', '--all', '--force', '.'], cwd=path, env=env, check=True)
        tree = kit.run(git + ['write-tree'], cwd=path, env=env, check=True).text
    parent = ['-p', parents[0]] if parents else []
    return kit.git(['commit-tree', tree, '-m', 'Web build'] + parent).text


def release_upload(target, path, branch='gh-pages', project=None, channel=None, version=None,
                   app_id=None, depot_id=None, user=None, script_dir=None):
    """Runs the checks of one target (for steam, writes the build scripts; for web, commits the
    build) and returns the command that publishes, which is never run. A failed check is a
    kit.KitError."""
    # Values end up in a command that the human or Claude runs and in .vdf files: accept only
    # safe characters.
    word = r'^[A-Za-z0-9._-]+$'
    assert_format(target, 'AppId', app_id, r'^\d+$')
    assert_format(target, 'DepotId', depot_id, r'^\d+$')
    assert_format(target, 'Project', project, r'^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$')
    assert_format(target, 'Channel', channel, word)
    assert_format(target, 'User', user, word)
    assert_format(target, 'Branch', branch, word)
    assert_format(target, 'Version', version, r'^[A-Za-z0-9._+-]+$')
    for name, value in (('Path', path), ('ScriptDir', script_dir)):
        if re.search(r'["`$\r\n;&|<>]', value or ''):
            stop_upload(target, '-%s contains a quote, newline or shell character.' % name)

    if not os.path.isdir(path):
        stop_upload(target, "build folder '%s' does not exist." % path)

    kind = target.lower()
    if kind == 'web':
        assert_tool(target, 'git', 'https://git-scm.com')
        assert_tool(target, 'gh', 'https://cli.github.com')
        if not kit.run(['gh', 'auth', 'status']).ok:
            stop_upload(target, "not logged in. Run 'gh auth login' yourself.")
        publish = 'git push origin %s:refs/heads/%s' % (commit_build(target, path, branch), branch)
    elif kind == 'itch':
        assert_tool(target, 'butler', 'https://itch.io/docs/butler')
        assert_param(target, 'Project', project)
        assert_param(target, 'Channel', channel)
        if not kit.run(['butler', 'status', '%s:%s' % (project, channel)]).ok:
            stop_upload(target, "butler is not logged in or cannot see '%s'. Run 'butler login' yourself." % project)
        publish = 'butler push "%s" %s:%s' % (path, project, channel)
        if version:
            publish += ' --userversion %s' % version
    elif kind == 'steam':
        assert_tool(target, 'steamcmd', 'https://developer.valvesoftware.com/wiki/SteamCMD')
        assert_param(target, 'AppId', app_id)
        assert_param(target, 'DepotId', depot_id)
        assert_param(target, 'User', user)
        # A cached login needs no password: it fails when the human has not logged in once.
        if not kit.run(['steamcmd', '+login', user, '+quit']).ok:
            stop_upload(target, "steamcmd is not logged in as '%s'. Run 'steamcmd +login %s' yourself." % (user, user))
        if not script_dir:
            script_dir = os.path.join(os.path.dirname(os.path.abspath(path)), 'steampipe')
        if re.search(r'["\r\n]', script_dir):
            stop_upload(target, '-ScriptDir contains a quote or newline.')
        os.makedirs(script_dir, exist_ok=True)
        root = _resolve(path).replace('\\', '/')
        depot_file = os.path.join(script_dir, 'depot_build_%s.vdf' % depot_id)
        app_file = os.path.join(script_dir, 'app_build_%s.vdf' % app_id)
        desc = version if version else 'build'
        depot = ('"DepotBuildConfig"\n{\n  "DepotID" "%s"\n  "ContentRoot" "%s"\n  "FileMapping"\n  {\n'
                 '    "LocalPath" "*"\n    "DepotPath" "."\n    "recursive" "1"\n  }\n}\n' % (depot_id, root))
        app = ('"AppBuild"\n{\n  "AppID" "%s"\n  "Desc" "%s"\n  "ContentRoot" "%s"\n  "BuildOutput" "%s"\n  "Depots"\n  {\n'
               '    "%s" "%s/depot_build_%s.vdf"\n  }\n}\n' % (
                   app_id, desc, root, os.path.join(script_dir, 'output').replace('\\', '/'),
                   depot_id, _resolve(script_dir).replace('\\', '/'), depot_id))
        for file, text in ((depot_file, depot), (app_file, app)):
            with open(file, 'wb') as handle:
                handle.write(_ascii(text))
        publish = 'steamcmd +login %s +run_app_build "%s" +quit' % (user, app_file)
    else:
        raise kit.KitError("release-upload: unknown target '%s' (expected %s)." % (target, ', '.join(TARGETS)))
    return publish


def _target(text):
    # Any case is accepted and shown as typed, as PowerShell did.
    if text.lower() not in TARGETS:
        raise argparse.ArgumentTypeError("invalid choice: '%s' (choose from %s)" % (text, ', '.join(TARGETS)))
    return text


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Pre-flight and publish command of one release target. Never publishes.')
    parser.add_argument('--target', required=True, type=_target, help=', '.join(TARGETS))
    parser.add_argument('--path', required=True, help='The folder of the build to upload.')
    parser.add_argument('--branch', default='gh-pages', help='web: the branch served by GitHub Pages.')
    parser.add_argument('--project', help='itch: user/game.')
    parser.add_argument('--channel', help='itch: the channel (for example html5, windows).')
    parser.add_argument('--version')
    parser.add_argument('--app-id', help='steam: Steamworks app id.')
    parser.add_argument('--depot-id', help='steam: Steamworks depot id.')
    parser.add_argument('--user', help='steam: the Steam account that uploads.')
    parser.add_argument('--script-dir', help='steam: the folder of the generated scripts.')
    arguments = parser.parse_args(argv)
    try:
        publish = release_upload(arguments.target, arguments.path, arguments.branch, arguments.project, arguments.channel,
                                 arguments.version, arguments.app_id, arguments.depot_id, arguments.user, arguments.script_dir)
    except kit.KitError as error:
        print(error, file=sys.stderr)
        return 1
    print('release-upload (%s): checks passed. Nothing was published.' % arguments.target)
    print('Publish command, to run unchanged and only when the human asks for this upload:')
    print('  %s' % publish)
    return 0


if __name__ == '__main__':
    sys.exit(main())
