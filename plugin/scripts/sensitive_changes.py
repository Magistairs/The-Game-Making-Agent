"""Shows what a pull request changes in the sensitive paths: those that can alter what
runs on the human's PC.

The list of paths is ../config/sensitive-paths.json, next to this script, so a pull
request cannot narrow the list used to check it. To it are added the toolchain files
(see toolchain_files.py), and the entries of sensitivePaths, of .tgma/config.json, as found
on the base branch, on the pull request head and in the checkout: each config can only add
paths. For a pull request into a proto/* branch, the config of baseBranch counts as well.
The script fetches the base branch and the pull request head, without touching the
working tree, then prints the head commit, the changed sensitive files and their diffs.
For a pull request into a proto/* branch, a file identical to origin/<baseBranch> is
left out (a base merge shows the drift of baseBranch as new) and named apart.
It also names the test files the head deletes (the deleted-test rule of diff_scan.py):
those need the human's confirmation too, whether or not a tgma/scan status is posted.
It fails on any failure: a caller must never read a failure as "nothing sensitive".

  --pr            Pull request number.
  --branch        A prototype branch of origin (proto/<slug>) instead of a pull request,
                  checked against origin/<baseBranch>.
  --project-dir   A folder of the project's checkout.
  --command-file  File holding a start command that is not in the config
                  (preview_pr.py --command-file): the files it names are sensitive too.
  --as-object     Print an object with Head (commit SHA), Base (branch the pull request
                  targets), Files (paths) and DeletedTests (paths) instead of the report.
  --auto-merge    Check the paths that keep a PR out of the auto merge lane instead:
                  alwaysPresent of sensitive-paths.json, plus autoMerge.excludedPaths of
                  .tgma/config.json on the base branch (all the sensitive paths when that
                  key is missing), plus the toolchain files and sensitivePaths. For a pull
                  request into a proto/* branch, the excludedPaths of baseBranch count as
                  well.
"""
import kit
import diff_scan
import generated_assets
import gh_lib
import ps_compat
import stub_rule
import toolchain_files

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile

# A prototype branch. The case of 'proto' is ignored, as PowerShell's ValidatePattern did.
BRANCH_PATTERN = re.compile(r'^[Pp][Rr][Oo][Tt][Oo]/[A-Za-z0-9][A-Za-z0-9._-]*$')


def invoke_checked(exe, arguments, cwd=None):
    """Runs a command and returns its output lines. Raises when it fails: its error output
    goes to stderr."""
    result = kit.run([exe] + list(arguments), cwd=cwd)
    if result.code != 0:
        if result.err:
            sys.stderr.write(result.err if result.err.endswith('\n') else result.err + '\n')
        raise kit.KitError('{} {} failed with exit code {}.'.format(exe, ' '.join(arguments), result.code))
    return ps_compat.output_lines(result.out)


def _has_output(lines):
    """Whether PowerShell takes the output of a command as true: more than one line, or one
    line that is not empty."""
    return len(lines) > 1 or (len(lines) == 1 and lines[0] != '')


def _committed_config(git, root, commit):
    """The path of the kit config in 'commit': '.tgma/config.json', else the one of the old
    folder (a project not migrated). '' when the commit has neither."""
    for name in kit.names():
        path = '.{}/config.json'.format(name)
        if _has_output(git(['-C', root, 'ls-tree', '--name-only', commit, '--', path])):
            return path
    return ''


def _truthy(values):
    return [value for value in ps_compat.as_list(values) if ps_compat.is_true(value)]


def _always_present(shared):
    always = kit.with_old_folder(_truthy(ps_compat.get_property(shared, 'alwaysPresent')))
    if not always:
        raise kit.KitError('No alwaysPresent path in sensitive-paths.json.')
    return always


def _is_object_with(data, name):
    """$data.PSObject.Properties.Name -contains name: only an object has the property."""
    return isinstance(data, dict) and ps_compat.has_member(data, name)


def get_auto_merge_patterns(shared, base_config):
    """The paths that keep a PR out of the auto merge lane: alwaysPresent, plus the
    autoMerge.excludedPaths of the base branch's config, or every sensitive path without it."""
    always = _always_present(shared)
    excluded = None
    if base_config:
        auto_merge = ps_compat.get_property(ps_compat.parse_json(base_config), 'autoMerge')
        if _is_object_with(auto_merge, 'excludedPaths'):
            excluded = _truthy(ps_compat.get_member(auto_merge, 'excludedPaths'))
    if excluded is None:
        excluded = kit.with_old_folder(_truthy(ps_compat.get_property(shared, 'paths')))
    return always + excluded


def get_prototype_block(base_config):
    """autoMerge.prototypes of baseBranch's config (a JSON text, or '' without one)."""
    if not base_config:
        return None
    auto_merge = ps_compat.get_property(ps_compat.parse_json(base_config), 'autoMerge')
    if auto_merge is None:
        return None
    return ps_compat.get_property(auto_merge, 'prototypes')


def test_prototype_lane(base_config):
    """True unless autoMerge.prototypes.enabled is set to something other than true."""
    block = get_prototype_block(base_config)
    if not _is_object_with(block, 'enabled'):
        return True
    return ps_compat.get_member(block, 'enabled') is True


def get_prototype_patterns(shared, base_config):
    """The paths that keep a child PR of a prototype out of the auto lane: alwaysPresent,
    plus autoMerge.prototypes.excludedPaths."""
    always = _always_present(shared)
    block = get_prototype_block(base_config)
    excluded = []
    if _is_object_with(block, 'excludedPaths'):
        excluded = _truthy(ps_compat.get_member(block, 'excludedPaths'))
    return always + excluded


def _is_prototype(base):
    """$base -like 'proto/*'."""
    return base.lower().startswith('proto/')


class _Found:
    """What one run found, before it is shown."""


def _find(pr, branch, project_dir, command_file, auto_merge):
    if branch:
        if not BRANCH_PATTERN.search(branch):
            raise kit.KitError('Cannot validate argument on parameter \'Branch\'. The argument "{}" does not '
                               'match the "^proto/[A-Za-z0-9][A-Za-z0-9._-]*$" pattern.'.format(branch))
    elif pr is None:
        raise kit.KitError('A pull request number or a prototype branch is needed.')

    list_file = generated_assets.SENSITIVE_PATHS_FILE
    shared = ps_compat.parse_json(ps_compat.read_all_text(list_file))
    patterns = kit.with_old_folder(_truthy(ps_compat.get_property(shared, 'paths')))
    if not patterns:
        raise kit.KitError('No sensitive path in {}.'.format(list_file))
    command = ''
    if command_file:
        command = ps_compat.read_all_text(ps_compat.resolve_path(command_file))

    def git(arguments):
        return invoke_checked('git', arguments, cwd=project_dir)

    found = _Found()
    root = ps_compat.trim(' '.join(git(['rev-parse', '--show-toplevel'])))
    local_config = kit.config_path(root)
    main_branch = 'main'
    if os.path.exists(local_config):
        configured = ps_compat.get_property(ps_compat.parse_json(ps_compat.read_all_text(local_config)),
                                            'baseBranch')
        if ps_compat.is_true(configured):
            main_branch = ps_compat.to_text(configured)
    if branch:
        base = main_branch
        git(['-C', root, 'fetch', '--quiet', 'origin',
             '+refs/heads/{0}:refs/remotes/origin/{0}'.format(base),
             '+refs/heads/{0}:refs/remotes/origin/{0}'.format(branch)])
        head = ps_compat.trim(' '.join(git(['-C', root, 'rev-parse', 'refs/remotes/origin/' + branch])))
    else:
        view = ps_compat.parse_json(gh_lib.gh_text(['pr', 'view', str(pr), '--json', 'baseRefName,headRefOid'],
                                                   cwd=project_dir))
        base = ps_compat.get_property(view, 'baseRefName')
        head = ps_compat.get_property(view, 'headRefOid')
        if not ps_compat.is_true(base) or not ps_compat.is_true(head):
            raise kit.KitError('Could not read pull request #{}.'.format(pr))
        base = ps_compat.to_text(base)
        head = ps_compat.to_text(head)
        git(['-C', root, 'fetch', '--quiet', 'origin', '+refs/heads/{0}:refs/remotes/origin/{0}'.format(base),
             'pull/{}/head'.format(pr)])
    commit_range = 'refs/remotes/origin/{}...{}'.format(base, head)

    configs = []  # (JSON text, whether it is the config of the head)
    base_config = ''
    for commit in ('refs/remotes/origin/' + base, head):
        config_file = _committed_config(git, root, commit)
        if config_file:
            text = '\n'.join(git(['-C', root, 'show', commit + ':' + config_file]))
            of_head = commit.lower() == head.lower()
            if not of_head:
                base_config = text
            configs.append((text, of_head))
    # Triage pushes a prototype branch without a PR, so the config of baseBranch counts as
    # well for a PR into it, in every mode: its paths only add to the others.
    main_config = ''
    if _is_prototype(base):
        git(['-C', root, 'fetch', '--quiet', 'origin', '+refs/heads/{0}:refs/remotes/origin/{0}'.format(main_branch)])
        config_file = _committed_config(git, root, 'refs/remotes/origin/' + main_branch)
        if config_file:
            main_config = '\n'.join(git(['-C', root, 'show',
                                         'refs/remotes/origin/{}:{}'.format(main_branch, config_file)]))
            configs.append((main_config, False))
    prototype_lane = False
    if auto_merge:
        prototype_lane = _is_prototype(base) and test_prototype_lane(main_config)
        if prototype_lane:
            # A child PR of a prototype: the adopt PR is the human review, so only alwaysPresent,
            # autoMerge.prototypes.excludedPaths and the toolchain files keep it out of the auto lane.
            patterns = get_prototype_patterns(shared, main_config)
        else:
            # Only the base branch's config counts: a PR cannot narrow the paths that check it.
            patterns = get_auto_merge_patterns(shared, base_config)
            # For a PR into a prototype branch, the stricter of the two excludedPaths wins.
            if _is_prototype(base):
                patterns = patterns + get_auto_merge_patterns(shared, main_config)
    if os.path.exists(local_config):
        configs.append((ps_compat.read_all_text(local_config), False))
    for text, of_head in configs:
        try:
            # The toolchain files run on the human's PC before the adopt review: they count for a
            # child PR too. Only the project's own sensitivePaths are left to the adopt PR.
            patterns = patterns + toolchain_files.get_toolchain_file(text, root)
            if not prototype_lane:
                patterns = patterns + generated_assets.get_configured_path(text)
        except Exception as error:
            if not of_head:
                raise
            # The runner knows this error by its start: the PR causes it, and no retry fixes it.
            raise kit.KitError('Cannot use .tgma/config.json of the pull request head: {}'.format(error))

    # The files of the start command count like those of toolchain.play.
    if command:
        patterns = patterns + toolchain_files.get_toolchain_file(json.dumps({'toolchain': {'play': command}}), root)

    # No rename detection: a file moved into or out of a sensitive path must show up.
    # The other options stop repository settings from hiding a change.
    diff_args = ['-C', root, '-c', 'core.quotepath=false', 'diff', '--no-color', '--no-ext-diff', '--no-textconv',
                 '--no-renames', '--ignore-submodules=none', '--submodule=short', '--text']
    out = git(diff_args + ['--name-status', '-z', commit_range])
    fields = [field for field in '\n'.join(out).split('\0') if field]

    changes = []  # (status, path)
    same_as_main = []
    for index in range(0, len(fields) - 1, 2):
        path = fields[index + 1]
        if not generated_assets.test_sensitive_path(path, patterns):
            continue
        # A base merge into proto/* shows the whole drift of baseBranch as new: a file equal
        # to origin/<baseBranch> (mode, type and content, or absent on both) is already accepted.
        if _is_prototype(base):
            mine = git(['-C', root, 'ls-tree', head, '--', ':(literal)' + path])
            theirs = git(['-C', root, 'ls-tree', 'refs/remotes/origin/' + main_branch, '--', ':(literal)' + path])
            if '\n'.join(mine) == '\n'.join(theirs):
                same_as_main.append(path)
                continue
        changes.append((fields[index], path))

    # The stub rule on the head: its stubs/ folder is extracted from the commit, never run.
    # A failing git or tar raises, so the script aborts: it never passes as clean.
    violations = []
    if _has_output(git(['-C', root, 'ls-tree', '--name-only', head, '--', 'stubs'])):
        stub_dir = tempfile.mkdtemp(prefix='tgma-stubs-')
        try:
            archive = os.path.join(stub_dir, 'stubs.tar')
            tree = os.path.join(stub_dir, 'tree')
            os.mkdir(tree)
            git(['-C', root, 'archive', '--format=tar', '--output=' + archive, head, 'stubs'])
            invoke_checked('tar', ['-xf', archive, '-C', tree], cwd=project_dir)
            violations = stub_rule.get_stub_violation(tree)
        finally:
            shutil.rmtree(stub_dir, ignore_errors=True)

    code, scan = diff_scan.scan(root, 'refs/remotes/origin/' + base, head)
    if code not in (0, 1):
        raise kit.KitError('diff_scan.py failed with exit code {}.'.format(code))
    deleted = [finding for finding in scan if finding['Rule'] == 'deleted-test']

    # A deleted test that is also sensitive is shown in the same one-line form.
    def shown_path(path):
        for finding in deleted:
            if finding.get('Path') == path:
                return finding['File']
        return path

    found.head = head
    found.base = base
    found.main_branch = main_branch
    found.changes = changes
    found.same_as_main = [shown_path(path) for path in same_as_main]
    found.violations = violations
    found.deleted_tests = [finding['File'] for finding in deleted]
    found.shown_path = shown_path
    found.diff = lambda path: git(diff_args + [commit_range, '--', ':(literal)' + path])
    return found


def get_sensitive_changes(pr=None, branch='', project_dir='.', command_file='', auto_merge=False):
    """What --as-object prints: a dict with Head, Base, Files, DeletedTests,
    SameAsBaseBranch, Violations and Fingerprint. Raises on any failure."""
    found = _find(pr, branch, project_dir, command_file, auto_merge)
    # A hash of the diff of every sensitive file against the base: the runner merges a PR that
    # only merged the base branch if this is the one the human accepted.
    text = ''
    for path in sorted((path for _status, path in found.changes), key=ps_compat.sort_key):
        text += '--- {}\n'.format(path) + '\n'.join(found.diff(path)) + '\n'
    fingerprint = hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()
    return {
        'Head': found.head,
        'Base': found.base,
        'Files': [found.shown_path(path) for _status, path in found.changes],
        'DeletedTests': found.deleted_tests,
        'SameAsBaseBranch': found.same_as_main,
        'Violations': found.violations,
        'Fingerprint': fingerprint,
    }


def get_report(pr=None, branch='', project_dir='.', command_file='', auto_merge=False):
    """The lines of the report, one at a time. Raises on any failure, which may come after
    the first lines."""
    found = _find(pr, branch, project_dir, command_file, auto_merge)
    yield 'Head: {}'.format(found.head)
    for violation in found.violations:
        yield 'Stub rule violated: {}'.format(violation)
    for file in found.deleted_tests:
        yield "Deleted test file (needs the human's confirmation): {}".format(file)
    if found.same_as_main:
        yield 'Left out, identical to origin/{} (already accepted there): {}'.format(
            found.main_branch, ', '.join(found.same_as_main))
    if not found.changes:
        yield 'No change to a sensitive path.'
        return
    yield 'Sensitive files changed: {} (A added, M modified, D deleted, T type changed)'.format(len(found.changes))
    for status, path in found.changes:
        yield '{} {}'.format(status, found.shown_path(path))
    for _status, path in found.changes:
        yield ''
        yield '===== {} ====='.format(found.shown_path(path))
        diff = found.diff(path)
        if not _has_output(diff):
            raise kit.KitError('Empty diff for {}.'.format(path))
        for line in diff:
            yield line


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='Shows what a pull request changes in the sensitive paths.')
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--pr', type=int)
    target.add_argument('--branch')
    parser.add_argument('--project-dir', default='.')
    parser.add_argument('--command-file', default='')
    parser.add_argument('--as-object', action='store_true')
    parser.add_argument('--auto-merge', action='store_true')
    arguments = parser.parse_args(argv)
    options = dict(pr=arguments.pr, branch=arguments.branch or '', project_dir=arguments.project_dir,
                   command_file=arguments.command_file, auto_merge=arguments.auto_merge)
    try:
        if arguments.branch is not None and not arguments.branch:
            raise kit.KitError('Cannot validate argument on parameter \'Branch\'. The argument "" does not '
                               'match the "^proto/[A-Za-z0-9][A-Za-z0-9._-]*$" pattern.')
        if arguments.as_object:
            print(kit.to_json(get_sensitive_changes(**options)))
        else:
            for line in get_report(**options):
                print(line)
    except Exception as error:
        sys.stderr.write('{}\n'.format(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
