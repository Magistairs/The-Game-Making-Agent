"""Shows what a pull request changes in the sensitive paths: those that can alter what
runs on the human's PC.

The list of paths is ../config/sensitive-paths.json, next to this script, so a pull
request cannot narrow the list used to check it. To it are added the toolchain files
(see toolchain_files.py), and the entries of sensitivePaths, of .tgma/config.json, as found
on the base branch, on the pull request head and in the checkout: each config can only add
paths. For a pull request into a proto/* branch, the config of baseBranch counts as well.
The script fetches the base branch and the pull request head, without touching the
working tree, then prints the head commit, the changed sensitive files and their diffs.
A changed submodule pin (gitlink) is sensitive whatever the paths, in both lanes.
For a pull request into a proto/* branch, a file identical to origin/<baseBranch> is
left out (a base merge shows the drift of baseBranch as new) and named apart.
A usable `## Generated assets` block in the pull request description makes the declared
script a sensitive file, changed or not (see generated_assets.py); a refused block is
reported with its error.
It also names the test files the head deletes (the deleted-test rule of diff_scan.py):
those need the human's confirmation too, whether or not a tgma/scan status is posted.
It fails on any failure: a caller must never read a failure as "nothing sensitive".

  --pr            Pull request number. The report then records what it showed in
                  .tgma/state/present/pr-<n>.shown.json of the main checkout (head,
                  files, deleted tests, hash of the sensitive diff) and ends with one
                  `Confirm list:` line, which present_action.py --confirm-shown confirms.
  --branch        A prototype branch of origin (proto/<slug>) instead of a pull request,
                  checked against origin/<baseBranch>.
  --project-dir   A folder of the project's checkout.
  --command-file  File holding a start command that is not in the config
                  (preview_pr.py --command-file): the files it names are sensitive too.
  --as-object     Print an object with Head (commit SHA), Base (branch the pull request
                  targets), Files (paths), Toolchain (those of Files that a toolchain
                  command names), ToolchainPins (changed submodule pins that hold a
                  toolchain file), DeletedTests (paths) and Generator (null, or Command,
                  Script, Paths, Error and Hash of the declared generator, and when usable
                  ScriptId and SensitivePaths, for the runner) instead of the report. When a toolchain file changes, every changed manifest and lockfile
                  is in Files.
  --auto-merge    Check the paths that keep a PR out of the auto merge lane instead:
                  alwaysPresent of sensitive-paths.json, plus autoMerge.excludedPaths of
                  .tgma/config.json on the base branch (all the sensitive paths when that
                  key is missing), plus the toolchain files and sensitivePaths. For a pull
                  request into a proto/* branch, the excludedPaths of baseBranch count as
                  well. With autoMerge.sensitive on the base branch, only gatePaths, the
                  excludedPaths written there and the toolchain files keep a PR out.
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


# What is in the kit's scripts folder and is not a top-level .py file.
_SHADOWING = re.compile(r'^plugin/scripts/(?![^/]+\.py$)', re.IGNORECASE)
# A top-level script of the kit's scripts folder.
_SCRIPT = re.compile(r'^plugin/scripts/[^/]+\.py$', re.IGNORECASE)
# Control characters and the Unicode line breaks.
_CONTROL_CHARS = re.compile(r'[\x00-\x1F\x7F-\x9F\u2028\u2029]+')


def safe_file_name(path):
    """A file name the agent chose, as a report or a comment can show it: one short line, no
    backtick, no mention, no HTML comment. Never for a comparison: the raw path is."""
    path = _CONTROL_CHARS.sub(' ', path).replace('`', "'").replace('@', '')
    return path.replace('<!--', '<! --')[:200]


def _safe_list(paths):
    return ', '.join(safe_file_name(path) for path in paths)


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
    """The path of the kit config in 'commit' ('.tgma/config.json'), or '' when the commit
    has none."""
    path = '.tgma/config.json'
    return path if _has_output(git(['-C', root, 'ls-tree', '--name-only', commit, '--', path])) else ''


def _truthy(values):
    return [value for value in ps_compat.as_list(values) if ps_compat.is_true(value)]


def _always_present(shared, released=False):
    """alwaysPresent, or gatePaths with autoMerge.sensitive on (released)."""
    name = 'gatePaths' if released else 'alwaysPresent'
    always = _truthy(ps_compat.get_property(shared, name))
    if not always:
        raise kit.KitError('No {} path in sensitive-paths.json.'.format(name))
    return always


def _is_object_with(data, name):
    """$data.PSObject.Properties.Name -contains name: only an object has the property."""
    return isinstance(data, dict) and ps_compat.has_member(data, name)


def _auto_merge_block(config):
    """autoMerge of a config (a JSON text, or '' without one)."""
    if not config:
        return None
    return ps_compat.get_property(ps_compat.parse_json(config), 'autoMerge')


def test_sensitive_lane(config):
    """True only when autoMerge.sensitive is exactly true: sensitive changes then merge
    alone when every gate is clean, except the gatePaths and the toolchain files."""
    auto_merge = _auto_merge_block(config)
    return _is_object_with(auto_merge, 'sensitive') and ps_compat.get_member(auto_merge, 'sensitive') is True


def _excluded_paths(block):
    """The excludedPaths of an autoMerge or autoMerge.prototypes block, checked."""
    excluded = _truthy(ps_compat.get_member(block, 'excludedPaths'))
    for pattern in excluded:
        generated_assets.check_excluded_pattern(pattern)
    return excluded


def get_auto_merge_patterns(shared, base_config, released=False):
    """The paths that keep a PR out of the auto merge lane: alwaysPresent, plus the
    autoMerge.excludedPaths of the base branch's config, or every sensitive path without it.
    released (autoMerge.sensitive): gatePaths plus those excludedPaths only."""
    always = _always_present(shared, released)
    excluded = None
    auto_merge = _auto_merge_block(base_config)
    if _is_object_with(auto_merge, 'excludedPaths'):
        excluded = _excluded_paths(auto_merge)
    if excluded is None:
        excluded = [] if released else _truthy(ps_compat.get_property(shared, 'paths'))
    return always + excluded


def get_prototype_block(base_config):
    """autoMerge.prototypes of baseBranch's config (a JSON text, or '' without one)."""
    auto_merge = _auto_merge_block(base_config)
    if auto_merge is None:
        return None
    return ps_compat.get_property(auto_merge, 'prototypes')


def test_prototype_lane(base_config):
    """True unless autoMerge.prototypes.enabled is set to something other than true."""
    block = get_prototype_block(base_config)
    if not _is_object_with(block, 'enabled'):
        return True
    return ps_compat.get_member(block, 'enabled') is True


def get_prototype_patterns(shared, base_config, released=False):
    """The paths that keep a child PR of a prototype out of the auto lane: alwaysPresent
    (gatePaths when released), plus autoMerge.prototypes.excludedPaths."""
    always = _always_present(shared, released)
    block = get_prototype_block(base_config)
    excluded = []
    if _is_object_with(block, 'excludedPaths'):
        excluded = _excluded_paths(block)
    return always + excluded


def _is_prototype(base):
    """$base -like 'proto/*'."""
    return base.lower().startswith('proto/')


def get_rules_fingerprint(project_dir='.', base=''):
    """A hash of what decides which files are sensitive, beside the pull request itself: the
    kit's list and checks, and the configs of the checkout, of baseBranch and of 'base' (the
    branch the pull request targets), the last two as last fetched. It fetches nothing and
    asks GitHub nothing: the session start runs it."""
    digest = hashlib.sha256()
    local_config = kit.config_path(project_dir)
    for path in (generated_assets.SENSITIVE_PATHS_FILE, __file__, toolchain_files.__file__, generated_assets.__file__,
                 local_config):
        try:
            with open(path, 'rb') as stream:
                digest.update(stream.read())
        except OSError:
            pass
        digest.update(b'\0')
    try:
        main_branch = ps_compat.get_property(ps_compat.parse_json(ps_compat.read_all_text(local_config)), 'baseBranch')
    except Exception:
        main_branch = ''
    configs = ['.{}/config.json'.format(name) for name in kit.names()]
    for branch in (ps_compat.to_text(main_branch) or 'main', base):
        if branch:
            # The blob ids of the config files.
            listed = kit.run(['git', 'ls-tree', 'refs/remotes/origin/' + branch, '--'] + configs, cwd=project_dir)
            digest.update(listed.out.encode('utf-8'))
        digest.update(b'\0')
    return digest.hexdigest()


def test_not_needed_holds(doc, project_dir='.'):
    """Whether a stored 'not-needed' security verdict still holds: the rules are those it was
    given under."""
    rules = ps_compat.to_text(ps_compat.get_member(doc, 'rules'))
    base = ps_compat.to_text(ps_compat.get_member(doc, 'base'))
    return bool(rules) and rules == get_rules_fingerprint(project_dir, base)


def test_security_agent(project_dir='.'):
    """False only when `securityAgent` is exactly false in the config of baseBranch, as last
    fetched from origin: never the checkout nor the branch of a pull request, which could then
    turn off its own review. A config that cannot be read leaves the agent on."""
    try:
        local = ps_compat.parse_json(ps_compat.read_all_text(kit.config_path(project_dir)))
        branch = ps_compat.to_text(ps_compat.get_member(local, 'baseBranch'))
    except Exception:
        branch = ''
    shown = kit.run(['git', 'show', 'refs/remotes/origin/{}:.tgma/config.json'.format(branch or 'main')], cwd=project_dir)
    if shown.code != 0:
        return True
    try:
        return ps_compat.get_member(ps_compat.parse_json(shown.out), 'securityAgent') is not False
    except ValueError:
        return True


class _Found:
    """What one run found, before it is shown."""


def _find(pr, branch, project_dir, command_file, auto_merge, local_head='', local_base=''):
    if branch:
        if not BRANCH_PATTERN.search(branch):
            raise kit.KitError('Cannot validate argument on parameter \'Branch\'. The argument "{}" does not '
                               'match the "^proto/[A-Za-z0-9][A-Za-z0-9._-]*$" pattern.'.format(branch))
    elif pr is None and not local_head:
        raise kit.KitError('A pull request number or a prototype branch is needed.')

    list_file = generated_assets.SENSITIVE_PATHS_FILE
    shared = ps_compat.parse_json(ps_compat.read_all_text(list_file))
    patterns = _truthy(ps_compat.get_property(shared, 'paths'))
    if not patterns:
        raise kit.KitError('No sensitive path in {}.'.format(list_file))
    command = ''
    if command_file:
        command = ps_compat.read_all_text(ps_compat.resolve_path(command_file))

    def git(arguments):
        return invoke_checked('git', arguments, cwd=project_dir)

    def fetch(root, *refs):
        # Never into a submodule: that would download the pin of a branch.
        git(['-C', root, 'fetch', '--quiet', '--no-recurse-submodules', 'origin'] + list(refs))

    found = _Found()
    root = ps_compat.trim(' '.join(git(['rev-parse', '--show-toplevel'])))
    body = ''  # the description of the pull request
    # Every sensitive path, whatever the mode: no generator script may be under one.
    script_patterns = list(patterns)
    local_config = kit.config_path(root)
    main_branch = 'main'
    if os.path.exists(local_config):
        configured = ps_compat.get_property(ps_compat.parse_json(ps_compat.read_all_text(local_config)),
                                            'baseBranch')
        if ps_compat.is_true(configured):
            main_branch = ps_compat.to_text(configured)
    if branch:
        base = main_branch
        fetch(root, '+refs/heads/{0}:refs/remotes/origin/{0}'.format(base),
              '+refs/heads/{0}:refs/remotes/origin/{0}'.format(branch))
        head = ps_compat.trim(' '.join(git(['-C', root, 'rev-parse', 'refs/remotes/origin/' + branch])))
    elif local_head:
        base, head = local_base or main_branch, local_head
        fetch(root, '+refs/heads/{0}:refs/remotes/origin/{0}'.format(base))
    else:
        view = ps_compat.parse_json(gh_lib.gh_text(['pr', 'view', str(pr), '--json', 'baseRefName,headRefOid,body'],
                                                   cwd=project_dir))
        body = ps_compat.to_text(ps_compat.get_property(view, 'body'))
        base = ps_compat.get_property(view, 'baseRefName')
        head = ps_compat.get_property(view, 'headRefOid')
        if not ps_compat.is_true(base) or not ps_compat.is_true(head):
            raise kit.KitError('Could not read pull request #{}.'.format(pr))
        base = ps_compat.to_text(base)
        head = ps_compat.to_text(head)
        fetch(root, '+refs/heads/{0}:refs/remotes/origin/{0}'.format(base), 'pull/{}/head'.format(pr))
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
        fetch(root, '+refs/heads/{0}:refs/remotes/origin/{0}'.format(main_branch))
        config_file = _committed_config(git, root, 'refs/remotes/origin/' + main_branch)
        if config_file:
            main_config = '\n'.join(git(['-C', root, 'show',
                                         'refs/remotes/origin/{}:{}'.format(main_branch, config_file)]))
            configs.append((main_config, False))
    prototype_lane = False
    # With autoMerge.sensitive on: the paths that would keep the PR out with it off, to name
    # what only the setting lets through. None when it is off.
    without_setting = None
    if auto_merge:
        prototype_lane = _is_prototype(base) and test_prototype_lane(main_config)
        if prototype_lane:
            # A child PR of a prototype: the adopt PR is the human review, so only alwaysPresent,
            # autoMerge.prototypes.excludedPaths and the toolchain files keep it out of the auto lane.
            patterns = get_prototype_patterns(shared, main_config)
            if test_sensitive_lane(main_config):
                without_setting, patterns = patterns, get_prototype_patterns(shared, main_config, released=True)
        else:
            # Only the base branch's config counts: a PR cannot narrow the paths that check it.
            # For a PR into a prototype branch, the stricter of the two configs wins.
            own = [base_config] + ([main_config] if _is_prototype(base) else [])
            patterns = [path for config in own for path in get_auto_merge_patterns(shared, config)]
            if all(test_sensitive_lane(config) for config in own):
                without_setting = patterns
                patterns = [path for config in own for path in get_auto_merge_patterns(shared, config, released=True)]
    if os.path.exists(local_config):
        configs.append((ps_compat.read_all_text(local_config), False))
    declaration = generated_assets.get_declaration_hash(body)
    toolchain = []
    for text, of_head in configs:
        try:
            # The toolchain files run on the human's PC before the adopt review: they count for a
            # child PR too. Only the project's own sensitivePaths are left to the adopt PR.
            named = toolchain_files.get_toolchain_file(text, root)
            toolchain += named
            patterns = patterns + named
            if declaration:
                script_patterns += named
                script_patterns += generated_assets.get_configured_path(text)
            if not prototype_lane:
                # autoMerge.sensitive lets the project's own sensitivePaths through too.
                if without_setting is None:
                    patterns = patterns + generated_assets.get_configured_path(text)
                else:
                    without_setting = without_setting + generated_assets.get_configured_path(text)
        except Exception as error:
            if not of_head:
                raise
            # The runner knows this error by its start: the PR causes it, and no retry fixes it.
            raise kit.KitError('Cannot use .tgma/config.json of the pull request head: {}'.format(error))

    # The files of the start command count like those of toolchain.play.
    if command:
        named = toolchain_files.get_toolchain_file(json.dumps({'toolchain': {'play': command}}), root)
        toolchain += named
        patterns = patterns + named
        script_patterns += named

    generator = None
    script_entry = []
    if declaration:
        generator = generated_assets.get_generated_assets(body, script_patterns)
        generator['Hash'] = declaration
        if not generator['Error']:
            script_entry = git(['-C', root, 'ls-tree', head, '--', ':(literal)' + generator['Script']])
            if not _is_regular_file(script_entry):
                generator['Error'] = ('the generator script must be a regular file of the pull request head: '
                                      + generator['Script'])
                generator['Command'] = generator['Script'] = ''
        if not generator['Error']:
            # For the runner, which runs it: the blob of the script, and where it may not write.
            generator['ScriptId'] = script_entry[0].split()[2]
            generator['SensitivePaths'] = script_patterns

    # No rename detection: a file moved into or out of a sensitive path must show up.
    # The other options stop repository settings from hiding a change.
    diff_options = ['--no-color', '--no-ext-diff', '--no-textconv', '--no-renames', '--ignore-submodules=none',
                    '--submodule=short', '--text']
    diff_args = ['-C', root, '-c', 'core.quotepath=false', 'diff'] + diff_options
    # Not through git(): it turns a carriage return in a path into a line feed.
    out = diff_scan.read_git_diff(root, diff_options + ['--raw', '-z', commit_range])
    fields = [field for field in out.split('\0') if field]

    changes = []  # (status, path)
    released = []  # paths that only autoMerge.sensitive lets through
    same_as_main = []
    pinned = []
    changed_toolchain = [path for path in fields[1::2]
                         if toolchain and generated_assets.test_sensitive_path(path, toolchain)]
    for index in range(0, len(fields) - 1, 2):
        # ':<old mode> <new mode> <old id> <new id> <status>'
        entry = fields[index].lstrip(':').split()
        status = entry[-1]
        path = fields[index + 1]
        # A submodule pin names code that no diff shows: always sensitive. A changed toolchain
        # file is run to test the PR, install included: every manifest and lockfile the PR
        # changes is then confirmed with it.
        held = ('160000' in entry[:2] or generated_assets.test_sensitive_path(path, patterns)
                or bool(changed_toolchain and toolchain_files.MANIFEST.search(path)))
        # A package folder or an extension module is imported before a gate module of the
        # same name, and so is a new top-level script (json.py): autoMerge.sensitive releases
        # only the top-level .py scripts that already exist.
        if without_setting and (_SHADOWING.match(path) or (status == 'A' and _SCRIPT.match(path))):
            held = True
        if not held and not (without_setting and generated_assets.test_sensitive_path(path, without_setting)):
            continue
        # A base merge into proto/* shows the whole drift of baseBranch as new: a file equal
        # to origin/<baseBranch> (mode, type and content, or deleted on both) is already accepted.
        # A name that is not UTF-8 was altered when read: git cannot be asked about it.
        if _is_prototype(base) and '\N{REPLACEMENT CHARACTER}' not in path:
            mine = git(['-C', root, 'ls-tree', head, '--', ':(literal)' + path])
            theirs = git(['-C', root, 'ls-tree', 'refs/remotes/origin/' + main_branch, '--', ':(literal)' + path])
            # No entry on either side proves nothing, unless the PR deletes the file.
            if mine == theirs and (mine or status == 'D'):
                same_as_main.append(path)
                continue
        if not held:
            released.append(path)
            continue
        changes.append((status, path))
        # A pin that holds a toolchain file: a test run keeps the base branch's pin.
        if '160000' in entry[:2] and any(name.lower().startswith(path.lower() + '/') for name in toolchain):
            pinned.append(path)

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
    found.released = released
    found.toolchain = [path for _status, path in changes if path in changed_toolchain]
    found.same_as_main = [shown_path(path) for path in same_as_main]
    found.pinned = [shown_path(path) for path in pinned]
    found.violations = violations
    found.deleted_tests = [finding['File'] for finding in deleted]
    found.shown_path = shown_path
    found.generator = generator
    # The script of a usable declaration, when its change is not already listed.
    found.script = ''
    found.script_entry = script_entry
    if generator and not generator['Error'] and generator['Script'] not in [path for _status, path in changes]:
        found.script = generator['Script']
    found.show = lambda path: git(['-C', root, 'show', '{}:{}'.format(head, path)])
    found.diff = lambda path: git(diff_args + [commit_range, '--', ':(literal)' + path])
    return found


def _is_regular_file(entries):
    """True if the `git ls-tree` output of a path is one plain file: not a folder, a symlink
    or a submodule, nor a missing path that the interpreter would complete (`node x` runs
    x.js, so the sensitive path check on `x` would not see the file that runs)."""
    return len(entries) == 1 and entries[0].split(' ')[0] in ('100644', '100755')


def get_report_key(doc):
    """A hash of a stored security verdict and its report ('verdict', 'report'): what tells
    that a blocking report is the one the human saw when they accepted the PR."""
    doc = doc if isinstance(doc, dict) else {}
    text = '{}\n{}'.format(doc.get('verdict') or '', doc.get('report') or '')
    return hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()


def _fingerprint(found):
    """A hash of the diff of every sensitive file against the base: the runner merges a PR that
    only merged the base branch if this is the one the human accepted."""
    text = ''
    for path in sorted((path for _status, path in found.changes), key=ps_compat.sort_key):
        text += '--- {}\n'.format(path) + '\n'.join(found.diff(path)) + '\n'
    # What the human accepts of a generator: its declaration and the script at the head.
    if found.generator and not found.generator['Error']:
        text += '=== {}\n{}\n'.format(found.generator['Hash'], '\n'.join(found.script_entry))
    return hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()


def _files(found):
    """The sensitive files to confirm, the script of a declared generator included."""
    files = [found.shown_path(path) for _status, path in found.changes]
    if found.script:
        files.append(found.script)
    return files


def get_shown_file(project_dir, pr):
    """The record of what the report showed the human of a pull request, in the main
    checkout's state (present_action.py --confirm-shown reads it). project_dir: the main
    checkout."""
    return kit.project_path(project_dir, 'state', 'present', 'pr-{}.shown.json'.format(int(pr)))


def get_sensitive_changes(pr=None, branch='', project_dir='.', command_file='', auto_merge=False, head='',
                          base=''):
    """What --as-object prints: a dict with Head, Base, Files, DeletedTests,
    SameAsBaseBranch, Released (sensitive paths that auto_merge lets through only because
    autoMerge.sensitive is on), Violations, Generator and Fingerprint. Raises on any failure.
    Instead of 'pr' or 'branch', 'head' is a local commit checked against origin/<base>
    (baseBranch when ''): the runner's, before its pull request exists."""
    found = _find(pr, branch, project_dir, command_file, auto_merge, head, base)
    return {
        'Head': found.head,
        'Base': found.base,
        'Files': _files(found),
        'Toolchain': [found.shown_path(path) for path in found.toolchain],
        'ToolchainPins': found.pinned,
        'DeletedTests': found.deleted_tests,
        'SameAsBaseBranch': found.same_as_main,
        'Released': found.released,
        'Violations': found.violations,
        'Generator': found.generator,
        'Fingerprint': _fingerprint(found),
    }


def _write_shown(file, doc):
    os.makedirs(os.path.dirname(file), exist_ok=True)
    with open(file, 'w', encoding='utf-8', newline='') as stream:
        stream.write(kit.to_json(doc, None))


def get_report(pr=None, branch='', project_dir='.', command_file='', auto_merge=False, pending=None):
    """The lines of the report, one at a time. Raises on any failure, which may come after
    the first lines. For a pull request (without auto_merge or command_file), once the whole
    report is out, it records what it showed (get_shown_file: head, files, deleted tests and
    fingerprint) and ends with the `Confirm list:` line, the files the human confirms.
    pending: a list; when given, the record is not written but appended to it as a function
    that writes it, for a caller that knows only later whether the report was shown whole."""
    found = _find(pr, branch, project_dir, command_file, auto_merge)
    for line in _report_lines(found):
        yield line
    if pr is None or auto_merge or command_file:
        return
    files = _files(found)
    file = get_shown_file(diff_scan.get_main_checkout(os.path.abspath(project_dir)), pr)
    doc = {'head': found.head, 'files': files, 'deletedTests': found.deleted_tests,
           'fingerprint': _fingerprint(found)}
    if pending is None:
        _write_shown(file, doc)
    else:
        pending.append(lambda: _write_shown(file, doc))
    yield ''
    yield 'Confirm list: {}'.format(_safe_list(ps_compat.unique(files + found.deleted_tests)) or 'none')


def _report_lines(found):
    yield 'Head: {}'.format(found.head)
    for violation in found.violations:
        # It holds a path, and is too long for safe_file_name.
        yield 'Stub rule violated: {}'.format(_CONTROL_CHARS.sub(' ', violation))
    for file in found.deleted_tests:
        yield "Deleted test file (needs the human's confirmation): {}".format(safe_file_name(file))
    if found.same_as_main:
        yield 'Left out, identical to origin/{} (already accepted there): {}'.format(
            found.main_branch, _safe_list(found.same_as_main))
    generator = found.generator
    if generator and generator['Error']:
        yield 'Generated assets block refused, do not merge: {}'.format(generator['Error'])
    elif generator:
        yield 'Declared generator (sensitive): `{}`, script {}, outputs: {}'.format(
            generator['Command'], generator['Script'], ', '.join(generator['Paths']))
    if found.script:
        yield ''
        yield '===== {} (declared generator) ====='.format(safe_file_name(found.script))
        lines = found.diff(found.script)
        if not _has_output(lines):
            yield 'Unchanged by this pull request. Its content at the head:'
            lines = found.show(found.script)
        for line in lines:
            yield line
    if not found.changes:
        if not found.script:
            yield 'No change to a sensitive path.'
        return
    yield 'Sensitive files changed: {} (A added, M modified, D deleted, T type changed)'.format(len(found.changes))
    for status, path in found.changes:
        yield '{} {}'.format(status, safe_file_name(found.shown_path(path)))
    if found.toolchain:
        yield 'Toolchain files, which the runner may execute on your PC once you confirm: {}'.format(
            _safe_list(found.shown_path(path) for path in found.toolchain))
    for _status, path in found.changes:
        yield ''
        yield '===== {} ====='.format(safe_file_name(found.shown_path(path)))
        diff = found.diff(path)
        if not _has_output(diff):
            raise kit.KitError('Empty diff for {}.'.format(safe_file_name(path)))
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
