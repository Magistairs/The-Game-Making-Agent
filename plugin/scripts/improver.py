"""Module of the runner: the run of the tgma:improver agent.

The agent only edits and commits in its own worktree, and writes files there. Everything
that leaves it is done here: the ticket and the PR, the issues on the kit repository, and
the removals from Claude memory. See docs/improver.md.

Public function: invoke_improver_step.

What the functions return to each other are dicts: a memory file ('source', 'copy',
'relative', 'text'), a kit issue ('name', 'invalid', 'title', 'body'), the checks of a PR
('lint', 'size', 'grew') and the run of the agent ('code', 'is_error', 'quota', 'result',
'json').
"""
import datetime
import os
import re
import shutil
import time
import unicodedata

import kit
import agent_counters
import backends
import block_triage
import improver_inputs
import lint_config
import memory_dirs
import ps_compat
import shared_memory
import readonly_guard
import redact
import runner_native
import runner_state
import runner_status
import runner_ticket_setup
import security_review
import trust

# Set once the current run has created its ticket or a kit proposal on GitHub.
IMPROVER_DELIVERED = False

_STATUS_DONE = re.compile(r'^\s*tgma-STATUS:\s*done\s*$', re.IGNORECASE | re.MULTILINE)
_TITLE_LINE = re.compile(r'^\s*tgma-TITLE:[ \t]*(\S[^\r\n]*)', re.IGNORECASE | re.MULTILINE)
_MARKER_LINES = re.compile(r'^\s*tgma-(STATUS|TITLE):.*$', re.IGNORECASE | re.MULTILINE)
# Line numbers and file sizes move with any edit: they do not make a finding new.
_VOLATILE = re.compile(r'(?<=\bline )\d+|\d+(?= characters long)', re.IGNORECASE)
# The improver's own checks, on top of the shared secret formats of redact.py.
_IMPROVER_CHECKS = [(name, re.compile(pattern, re.IGNORECASE)) for name, pattern in [
    ('credential assignment', r'(api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|password)'
                              r'\s*[:=]\s*[\'"]?[A-Za-z0-9_\-\/+=]{16,}'),
    ('sensitive credential path', r'(\.ssh/id_|credentials\.json|\.aws/credentials|\.netrc)'),
]]


def _local_stamp():
    """The local time as 20261210-101500, for the names of logs and backups."""
    return kit.utc_now().astimezone().strftime('%Y%m%d-%H%M%S')


def _full_path(path):
    """The absolute form of a path, which need not exist."""
    full = os.path.abspath(path)
    if os.name != 'nt' and full.startswith('//'):
        full = '/' + full.lstrip('/')
    return full


def _markdown_files(folder, recurse=False):
    """The *.md files of a folder, by name, then (with 'recurse') those of each subfolder.
    Hidden files and folders are left out, and a link to a folder is not followed."""
    files = []
    folders = []
    for entry in os.scandir(folder):
        if _hidden(entry):
            continue
        if entry.is_dir():
            if not entry.is_symlink():
                folders.append(entry.path)
        elif entry.name.lower().endswith('.md'):
            files.append(entry.path)
    files.sort(key=_name_key)
    if recurse:
        for sub in sorted(folders, key=_name_key):
            files.extend(_markdown_files(sub, True))
    return files


def _name_key(path):
    """Sorts paths by name, ignoring case."""
    return ps_compat.sort_key(os.path.basename(path).lower())


def _hidden(entry):
    if os.name == 'nt':
        return bool(getattr(entry.stat(), 'st_file_attributes', 0) & 2)
    return entry.name.startswith('.')


def _cut(text, length):
    """The first 'length' characters as .NET counts them (UTF-16 units)."""
    units = ps_compat.utf16(text)[:length]
    return units.encode('utf-16-le', 'surrogatepass').decode('utf-16-le', 'replace')


def _number(value):
    """A value of a JSON document as PowerShell prints it in a log line: 2 for 2.0 and
    1E-05 for 0.00001. The decimal separator is always a point."""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value).upper()
    return ps_compat.to_text(value)


def _remove_file(path):
    try:
        os.remove(path)
    except OSError:
        pass


def test_improver_due():
    """True if the trigger of the improver is due. A failure only warns."""
    try:
        return bool(agent_counters.test_agent_trigger('improver')['due'])
    except Exception as error:
        runner_status.write_log('Warning: could not check the improver trigger: {}'.format(error))
        return False


def convert_to_improver_scope(path=''):
    """Claude Code resolves tool file paths to POSIX absolute paths (/home/... or /c/... on
    Windows), so ./ rules match only when explicitly scoped to the worktree's POSIX path."""
    if not path:
        return './**'
    p = path.rstrip('\\/')
    drive = re.match(r'^([A-Za-z]):[\\/]?(.*)$', p)
    if drive:
        p = '/' + drive.group(1).lower() + '/' + drive.group(2)
    p = p.replace('\\', '/')
    if not p.startswith('/'):
        p = '/' + p
    return '/{}/**'.format(p.rstrip('/'))


def get_claude_deny_scopes():
    """Claude Code's folders (credentials, settings, transcripts) no unattended agent may
    touch: ~/.claude, and the CLAUDE_CONFIG_DIR profile when set."""
    configured = os.environ.get('CLAUDE_CONFIG_DIR')
    custom = [convert_to_improver_scope(os.path.abspath(configured))] if configured else []
    return ['~/.claude/**'] + custom


def new_improver_settings(model='', worktree='', out_file=None):
    """The permissions of an improver run, passed with --settings. Returns the path of the
    file, 'out_file' or improver-settings.json in the state folder."""
    scope = convert_to_improver_scope(worktree)
    allow = ['{}({})'.format(tool, scope) for tool in ('Read', 'Edit', 'Write', 'Glob', 'Grep')]
    for p in ['git status', 'git diff', 'git log', 'git show', 'git add', 'git commit', 'git rm', 'git mv',
              'git restore', 'git ls-files', 'git grep']:
        allow += ['Bash({})'.format(p), 'Bash({} *)'.format(p), 'PowerShell({})'.format(p), 'PowerShell({} *)'.format(p)]
    # Deny sensitive user config/credentials and parent traversal without matching the worktree itself
    # (blanket //** or ~/** denies would override allow rules and lock out the worktree).
    deny = []
    for tool in ['Read', 'Edit', 'Write', 'Glob', 'Grep']:
        for deny_scope in ['../*', '../**', '~/.ssh/**', '~/.aws/**', '~/.gnupg/**', '~/.tgma/secrets.json'] + get_claude_deny_scopes():
            deny.append('{}({})'.format(tool, deny_scope))
    for p in ['git push', 'gh']:
        deny += ['Bash({})'.format(p), 'Bash({} *)'.format(p), 'PowerShell({})'.format(p), 'PowerShell({} *)'.format(p)]
    for p in ['git add -f', 'git add --force', 'git add -f *', 'git add * -f', 'git add * -f *', 'git add *--force*']:
        deny += ['Bash({})'.format(p), 'PowerShell({})'.format(p)]
    # Block git config overrides, external workdirs, file writes, external diff/textconv, and grep pagers.
    for p in ['git -c *', 'git * -c *', 'git -C *', 'git * -C *',
              'git *--output*', 'git *--ext-diff*', 'git *--textconv*', 'git *--no-index*',
              'git grep -O*', 'git grep * -O*', 'git grep *--open-files-in-pager*']:
        deny += ['Bash({})'.format(p), 'PowerShell({})'.format(p)]
    path = out_file or os.path.join(runner_state.STATE_DIR, 'improver-settings.json')
    settings = {'model': model, 'permissions': {'allow': allow, 'deny': ps_compat.unique(deny)},
                'hooks': readonly_guard.get_read_only_guard_hooks(path)}
    runner_status.write_utf8_file(path, kit.to_json(settings))
    return path


# ---------------------------------------------------------------- memory

def _memory_warning(message):
    runner_status.write_log(message)


def _log_memory_warnings():
    """Sends the warnings of memory_dirs to the log of the runner: in PowerShell its
    functions find Write-Log there."""
    memory_dirs.write_log = _memory_warning


def copy_improver_memory(destination=''):
    """Copies the memory of the project and of its worktrees into 'destination', one
    numbered folder each (index.txt tells which, and marks shared memory). Returns, for each file, what is needed to
    apply the agent's removals afterwards."""
    os.makedirs(destination, exist_ok=True)
    _log_memory_warnings()
    claude_home = memory_dirs.get_claude_home()
    index = []
    copied = []
    folders = memory_dirs.get_claude_project_folders(runner_state.PROJECT_DIR, os.path.join(claude_home, 'projects'))
    # Memory every project shares: a removal waits until the other improvers have read it.
    shared = memory_dirs.is_shared_auto_memory(runner_state.PROJECT_DIR, claude_home)
    for memory in memory_dirs.get_claude_memory_directories(runner_state.PROJECT_DIR, claude_home, folders):
        number = len(index)
        index.append('{} = {}{}'.format(number, memory, ' (shared memory)' if shared else ''))
        for file in _markdown_files(memory, recurse=True):
            relative = os.path.join(str(number), file[len(memory) + 1:])
            copy = os.path.join(destination, relative)
            os.makedirs(os.path.dirname(copy), exist_ok=True)
            text = ps_compat.read_all_text(file)
            runner_status.write_utf8_file(copy, text)
            copied.append({'source': file, 'copy': copy, 'relative': relative, 'text': text, 'shared': shared})
    runner_status.write_utf8_file(os.path.join(destination, 'index.txt'), '\n'.join(index) + '\n')
    return copied


def test_only_removes(old='', new=''):
    """True if every line of 'new' that is not blank is a line of 'old', no more times than
    there."""
    left = {}
    for line in re.split(r'\r?\n', old):
        left[line] = left.get(line, 0) + 1
    for line in re.split(r'\r?\n', new):
        if not ps_compat.trim(line):
            continue
        if left.get(line, 0) <= 0:
            return False
        left[line] -= 1
    return True


def test_improver_memory_path(path=''):
    """True only for a markdown file inside the autoMemoryDirectory when one is set, else
    inside <userHome>/.claude/projects/<project>/memory/."""
    if not path:
        return False
    _log_memory_warnings()
    claude_home = memory_dirs.get_claude_home()
    if not claude_home:
        return False
    auto = memory_dirs.get_auto_memory_directory(runner_state.PROJECT_DIR, claude_home)
    if auto:
        root = auto.replace('\\', '/').rstrip('/') + '/'
        norm_path = _full_path(path).replace('\\', '/')
        return ps_compat.starts_with_ignore_case(norm_path, root) and ps_compat.equals_ignore_case(norm_path[-3:], '.md')
    projects_root = _full_path(os.path.join(claude_home, 'projects')).rstrip('\\/')
    norm_root = projects_root.replace('\\', '/') + '/'
    norm_full = _full_path(path).replace('\\', '/')
    if not ps_compat.starts_with_ignore_case(norm_full, norm_root):
        return False
    if not ps_compat.equals_ignore_case(norm_full[-3:], '.md'):
        return False
    rel = norm_full[len(norm_root):]
    return bool(re.search(r'^[^/]+/memory/.+\.md$', rel, re.IGNORECASE))


def test_through_link(path=''):
    """True if the file, or a folder between it and the memory folder, is a symlink or
    junction."""
    _log_memory_warnings()
    stop = memory_dirs.get_auto_memory_directory(runner_state.PROJECT_DIR, memory_dirs.get_claude_home())
    if stop:
        stop = stop.rstrip('\\/')
    item = _full_path(path).rstrip('\\/')
    while item:
        if stop:
            if item.lower() == stop.lower():
                return False
        elif os.path.basename(item).lower() == 'memory':
            return False
        if kit.is_link(item):
            return True
        parent = os.path.dirname(item)
        if parent == item:
            break
        item = parent
    return False


def update_improver_memory(files=None):
    """Applies to Claude memory what the agent removed from the copies. A copy that only
    says TGMA-DELETE deletes its file. Nothing else is ever written, and the old file is
    kept in .tgma/state/memory-backup/."""
    backup = os.path.join(runner_state.STATE_DIR, 'memory-backup', _local_stamp())
    for file in [file for file in files or [] if file]:
        if not os.path.isfile(file['copy']):
            continue
        if not test_improver_memory_path(file['source']):
            runner_status.write_log('Warning: improver: ignoring memory path outside Claude project memory: {}'.format(file['source']))
            continue
        if test_through_link(file['source']):
            runner_status.write_log('Warning: improver: {} is, or is under, a link, so it stays as it is.'.format(file['source']))
            continue
        new = ps_compat.read_all_text(file['copy'])
        if new == file['text']:
            continue
        if not os.path.isfile(file['source']) or ps_compat.read_all_text(file['source']) != file['text']:
            runner_status.write_log('Warning: improver: {} changed during the run, so it stays as it is.'.format(file['source']))
            continue
        delete = ps_compat.trim(new) == 'TGMA-DELETE'
        if not delete and not test_only_removes(file['text'], new):
            runner_status.write_log(
                'Warning: improver: the new version of {} does more than remove lines, so it is ignored.'.format(file['source']))
            continue
        if file.get('shared') and not shared_memory.test_read_by_all(file['source']):
            shared_memory.add_pending(file, new)
            runner_status.write_log('Improver: removal from {} waits until the other improvers that read this shared '
                                    'memory have read it.'.format(file['source']))
            continue
        kept = os.path.join(backup, file['relative'])
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        shutil.copy2(file['source'], kept)
        if delete:
            os.remove(file['source'])
        else:
            runner_status.write_utf8_file(file['source'], new)
        runner_status.write_log('Improver: removed memory from {} (old version in {}).'.format(file['source'], kept))


# ---------------------------------------------------------------- known issues

def get_known_issue_lines(repository=''):
    """Open issues and PRs, and refused issues, of a repository (owner/name), from trusted
    authors only. Among its 500 newest."""
    lines = []
    jq = '[.[] | {number, title, state, state_reason, author_association}]'
    for page in range(1, 6):
        items = [item for item in ps_compat.as_list(runner_native.invoke_gh_json(
            ['api', '-X', 'GET', 'repos/{}/issues'.format(repository), '-f', 'state=all', '-f', 'per_page=100',
             '-f', 'page={}'.format(page), '--jq', jq])) if ps_compat.is_true(item)]
        for item in items:
            if not trust.test_trusted_association(item):
                continue
            number = ps_compat.to_text(ps_compat.get_member(item, 'number'))
            title = ps_compat.to_text(ps_compat.get_member(item, 'title'))
            if ps_compat.to_text(ps_compat.get_member(item, 'state')).lower() == 'open':
                lines.append('- #{} open: {}'.format(number, title))
            elif ps_compat.to_text(ps_compat.get_member(item, 'state_reason')).lower() == 'not_planned':
                lines.append('- #{} refused: {}'.format(number, title))
        if len(items) < 100:
            break
    return lines


def get_repository_slug(url=''):
    """owner/name of a GitHub repository URL."""
    return re.sub(r'(\.git)?/?$', '', re.sub(r'^https://github\.com/', '', url, flags=re.IGNORECASE), flags=re.IGNORECASE)


RECENT_CLOSED_DAYS = 7  # a closed kit issue still counts as a duplicate this long
MIN_SHARED_WORDS = 2  # words of 4+ letters that a title shares with an issue to be a likely duplicate


def closed_since(now):
    """The ISO time before which a closed issue no longer counts as a recent one."""
    return (now - datetime.timedelta(days=RECENT_CLOSED_DAYS)).strftime('%Y-%m-%dT%H:%M:%SZ')


def is_recent_closed(item, now):
    """True for an issue closed in the last RECENT_CLOSED_DAYS days (ISO UTC text compares in order)."""
    closed_at = item.get('closed_at')
    return bool(closed_at) and closed_at >= closed_since(now)


def get_recent_kit_issues(repository, now):
    """Open issues and pull requests of the kit repository (owner/name), and those closed in the
    last 7 days, from trusted authors only, as dicts with number, title, state."""
    items = []
    jq = '[.[] | {number, title, state, closed_at, author_association}]'
    for state, extra in (('open', []), ('closed', ['-f', 'since=' + closed_since(now)])):
        for page in range(1, 6):
            found = [item for item in ps_compat.as_list(runner_native.invoke_gh_json(
                ['api', '-X', 'GET', 'repos/{}/issues'.format(repository), '-f', 'state=' + state, '-f', 'per_page=100',
                 '-f', 'page={}'.format(page)] + extra + ['--jq', jq])) if ps_compat.is_true(item)]
            items += [item for item in found if trust.test_trusted_association(item)
                      and (state == 'open' or is_recent_closed(item, now))]
            if len(found) < 100:
                break
    return items


def find_possible_duplicates(title, items):
    """'Possible duplicates: #a (open), #b (closed)' for the issues that share MIN_SHARED_WORDS
    words with the title, or ''."""
    def words(text):
        return set(re.findall(r'[a-z]{4,}', re.sub(r'^kit proposal:', '', text.lower().strip())))
    wanted = words(title)
    found = ['#{} ({})'.format(item['number'], item['state']) for item in items
             if len(wanted & words(item['title'])) >= MIN_SHARED_WORDS]
    return 'Possible duplicates: ' + ', '.join(found) if found else ''


def write_known_issues(path='', kit=''):
    """What the agent must not propose again, since it cannot call gh itself."""
    repositories = {'This repository': '{owner}/{repo}'}
    if kit:
        repositories['Kit repository'] = get_repository_slug(kit)
    text = []
    for title, repository in repositories.items():
        text.append('## {}\n'.format(title))
        try:
            lines = get_known_issue_lines(repository)
            if not lines:
                lines = ['None.']
        except Exception as error:
            runner_status.write_log('Warning: improver: could not list the issues of {}: {}'.format(repository, error))
            lines = ['Could not be read.']
        text.append('\n'.join(lines) + '\n')
    runner_status.write_utf8_file(path, '\n'.join(text))


# ---------------------------------------------------------------- delivery

def read_kit_issues(folder=''):
    """The issues the agent wrote for the kit repository: '# <title>', then the body.
    'invalid' is true for a file without both."""
    issues = []
    if not os.path.isdir(folder):
        return issues
    for file in _markdown_files(folder):
        text = ps_compat.trim(ps_compat.read_all_text(file))
        match = re.match(r'#[ \t]+([^\r\n]+)\r?\n(.+)\Z', text, re.DOTALL)
        issues.append({
            'name': os.path.basename(file),
            'invalid': not match,
            'title': ps_compat.trim(match.group(1)).replace('"', "'") if match else '',
            'body': ps_compat.trim(match.group(2)) if match else '',
        })
    return issues


def get_kit_repository():
    """The repository that the plugin's manifest names: the public one. Kit issues are tracked
    in kit.kit_issue_repository()."""
    manifest_path = os.path.join(kit.PLUGIN_ROOT, '.claude-plugin', 'plugin.json')
    manifest = ps_compat.parse_json(ps_compat.read_all_text(manifest_path))
    return ps_compat.to_text(runner_native.get_opt(manifest, 'repository', ''))


def publish_kit_issues(issues=None, repository='', now=None):
    """Files kit proposals as status:proposed issues on the project repository so the human
    reviews them at triage before forwarding anything to a potentially public kit
    repository. A proposal names the open and recently closed kit issues that look like it."""
    if not issues:
        return
    target = 'tgma kit'
    known = []
    if repository:
        target = repository
        try:
            known = get_recent_kit_issues(get_repository_slug(repository),
                                          now or datetime.datetime.now(datetime.timezone.utc))
        except Exception as error:
            runner_status.write_log('Warning: improver: could not search the kit issues for duplicates: {}'.format(error))
    for issue in issues:
        raw_title = _issue_title(issue['title'])
        if not re.match(r'Kit proposal:', raw_title, re.IGNORECASE):
            raw_title = 'Kit proposal: ' + raw_title
        body = ('Proposed by the tgma improver for the kit repository ({}). Review at triage before forwarding to the kit.\n\n{}'
                .format(target, issue['body']))
        duplicates = find_possible_duplicates(raw_title, known)
        if duplicates:
            body += '\n\n' + duplicates
        url = _create_proposed_issue(raw_title, body)
        runner_status.write_log('Improver: kit proposal filed for triage: {}'.format(url))


def publish_project_issues(issues=None):
    """Files what the audit of the project's instructions leaves to the human, as
    status:proposed issues."""
    for issue in issues or []:
        url = _create_proposed_issue(_issue_title(issue['title']), 'Proposed by the tgma improver.\n\n' + issue['body'])
        runner_status.write_log('Improver: ticket filed for triage: {}'.format(url))


def _issue_title(title):
    return ps_compat.trim(re.sub(r'[\x00-\x1F\x7F]', ' ', title.replace('"', "'")).rstrip('\\'))


def _create_proposed_issue(title, body):
    """Returns the URL of the new issue."""
    global IMPROVER_DELIVERED
    if len(ps_compat.utf16(title)) > 120:
        title = _cut(title, 117).rstrip(ps_compat.DOTNET_WHITE_SPACE) + '...'
    file = os.path.join(runner_state.STATE_DIR, 'proposed-issue.md')
    runner_status.write_utf8_file(file, body)
    try:
        res = runner_native.invoke_gh(['issue', 'create', '--title', title, '--label', 'type:workflow,status:proposed',
                                       '--body-file', file])
        IMPROVER_DELIVERED = True
        return res.out
    finally:
        _remove_file(file)


def test_improver_committed_paths(worktree='', base=''):
    """Refuses commits that touch .tgma/state/ or any gitignored path before pushing."""
    res = runner_native.invoke_git(['-c', 'core.quotepath=false', 'diff', '--no-color', '--no-ext-diff', '--no-textconv',
                                    '--no-renames', '--name-only', 'origin/{}..HEAD'.format(base)], worktree)
    if res.code != 0:
        raise kit.KitError('git diff failed while checking committed paths.')
    changed = [line for line in (ps_compat.trim(line) for line in re.split(r'\r?\n', res.out)) if line]
    for p in changed:
        norm = re.sub(r'^(\./)+', '', p.replace('\\', '/'))
        if re.search(r'(^|/)\.tgma/state(/|$)', norm, re.IGNORECASE):
            raise kit.KitError("committed path '{}' is inside .tgma/state/.".format(norm))
    if changed:
        ign = runner_native.invoke_git(['check-ignore', '--'] + changed, worktree, allow_fail=True)
        if ign.code == 0 and ps_compat.trim(ign.out):
            raise kit.KitError('committed changes include gitignored file(s).')


def find_improver_secret(text=''):
    """Deterministic secret/credential scan. Returns the matched category name or ''."""
    if not text:
        return ''
    for name, pattern in redact.SECRET_PATTERNS + _IMPROVER_CHECKS:
        if pattern.search(text):
            return name
    return ''


def get_improver_lint(worktree=''):
    """The findings of the config lint of this kit, never the worktree's copy, on
    'worktree': one '<file>: <check>: <message>' text each. A notice (something that works)
    is no finding."""
    try:
        findings = lint_config.lint(worktree)
    except Exception:
        raise kit.KitError('the config lint failed')
    return ['{}: {}: {}'.format(finding['file'], finding['check'], finding['message'])
            for finding in findings if finding.get('level') != 'notice']


def get_improver_checks(worktree='', base='', before=None):
    """What the PR body says about the change: the findings the lint did not have in
    'before', and the lines added and removed in what it reads. A failure is reported, and
    never blocks the PR."""
    try:
        # The case of a finding does not count, as in the PowerShell table this was.
        known = {}
        for finding in before or []:
            key = _VOLATILE.sub('N', finding).lower()
            known[key] = known.get(key, 0) + 1
        new = []
        for finding in get_improver_lint(worktree):
            key = _VOLATILE.sub('N', finding).lower()
            if known.get(key, 0) > 0:
                known[key] -= 1
            else:
                new.append(finding)
        lint = 'Config lint: no new finding'
        # A code block, so that a quoted line mentions nobody and closes no issue.
        # Capped: the findings quote files the agent wrote, and a body past GitHub's limit fails the PR.
        if new:
            shown = []
            for finding in new[:20]:
                # As .NET counts: a character outside the basic plane is two, and both go.
                text = ''.join(' ' if unicodedata.category(character).startswith('C') else character
                               for character in ps_compat.utf16(finding))
                shown.append(text[:300] + '...' if len(text) > 300 else text)
            more = ''
            if len(new) > len(shown):
                more = '\n({} more not shown)'.format(len(new) - len(shown))
            lint = 'Config lint: {} new finding(s)\n\n```text\n{}{}\n```'.format(len(new), '\n'.join(shown), more)
        # A finding may quote an ignored file, which the scan of the diff does not read.
        if find_improver_secret(lint):
            lint = 'Config lint: {} new finding(s), left out: they match a secret pattern'.format(len(new))
    except Exception as error:
        runner_status.write_log('Warning: improver: {}'.format(error))
        lint = 'Config lint: failed, nothing was checked'

    grew = False
    try:
        # The files the config lint reads, deleted ones included.
        folders = r'\.claude/(rules|agents|skills)'
        plugin = ps_compat.to_text(runner_native.get_opt(runner_state.CONFIG, 'pluginDir', '')).replace('\\', '/')
        if plugin:
            plugin = re.sub(r'^\.$', '', re.sub(r'^(\./)+', '', plugin).strip('/'))
            if plugin:
                plugin = re.escape(plugin + '/')
            folders += '|{}(agents|skills)'.format(plugin)
        read = re.compile(r'^(CLAUDE(\.local)?\.md|\.claude/CLAUDE\.md|({})/.+\.md)$'.format(folders), re.IGNORECASE)
        added = 0
        removed = 0
        numstat = runner_native.invoke_git(['-c', 'core.quotepath=false', 'diff', '--no-ext-diff', '--no-textconv',
                                            '--no-renames', '--numstat', 'origin/{}..HEAD'.format(base)], worktree).out
        for line in re.split(r'\r?\n', numstat):
            # Binary files have '-' counts and are left out.
            parts = line.split('\t', 2)
            if len(parts) == 3 and read.search(parts[2]) and parts[0] != '-':
                added += ps_compat.to_int(parts[0])
                removed += ps_compat.to_int(parts[1])
        grew = added > removed
        size = 'Rules, agents and skills: {} line(s) added, {} removed'.format(added, removed)
        if grew:
            size = '**More added than removed.** ' + size
    except Exception as error:
        runner_status.write_log('Warning: improver: could not count the changed lines: {}'.format(error))
        size = 'Rules, agents and skills: the changed lines could not be counted'
    return {'lint': lint, 'size': size, 'grew': grew}


def publish_improvement_pr(worktree='', base='', title='', summary='', checks=None):
    """One ticket, in review, and its PR: always in the present lane (merge:present), never
    tested unattended before security and human review, and checked by the security agent.
    If the PR cannot be opened, the ticket goes to ready, so that the implementer finishes
    it. False when nothing was pushed because the change holds a GitHub workflow."""
    global IMPROVER_DELIVERED
    file = os.path.join(runner_state.STATE_DIR, 'improver-body.md')
    runner_status.write_utf8_file(file, '## Context\nProposed by the tgma improver.\n\n{}\n\n## Acceptance criteria\n'
                                        '- [ ] The changes described above are made.'.format(summary))
    url = ps_compat.trim(runner_native.invoke_gh(['issue', 'create', '--title', title, '--label',
                                                  'type:workflow,status:in-progress,merge:present', '--body-file', file]).out)
    issue = re.search(r'/issues/(\d+)$', url)
    if not issue:
        raise kit.KitError('gh issue create returned no issue URL: {}'.format(url))
    n = int(issue.group(1))
    # From here the implementer finishes the ticket if the PR fails.
    IMPROVER_DELIVERED = True
    branch = 'tgma/issue-{}'.format(n)
    try:
        if runner_ticket_setup.stop_workflow_push(n, worktree, [base]):
            return False
        head = ps_compat.trim(runner_native.invoke_git(['rev-parse', 'HEAD'], worktree).out)
        runner_native.invoke_git(['push', 'origin', 'HEAD:refs/heads/{}'.format(branch)], worktree)
        test_note = '\n\n**Unattended tests skipped:** improver PRs are never tested unattended before security and human review.'
        text = '{}\n\n{}'.format(summary, checks['lint'])
        # Growth is said first, before the agent's own summary.
        if checks['grew']:
            text = '{}\n\n{}'.format(checks['size'], text)
        else:
            text = '{}\n\n{}'.format(text, checks['size'])
        runner_status.write_utf8_file(file, '{}{}\n\nCloses #{}'.format(text, test_note, n))
        pr = runner_native.invoke_gh(['pr', 'create', '--base', base, '--head', branch, '--title', title, '--body-file', file]).out
        runner_status.write_log('Improver: PR opened for #{}: {}'.format(n, pr))
        runner_native.set_issue_status(n, 'status:in-review')
        pull = re.search(r'/pull/(\d+)\s*$', pr)
        if pull:
            security_review.invoke_security_review(n, int(pull.group(1)), head)
        return True
    except Exception:
        try:
            runner_native.set_issue_status(n, 'status:ready')
        except Exception as error:
            runner_status.write_log('Could not set #{} to ready: {}'.format(n, error))
        raise
    finally:
        _remove_file(file)


# ---------------------------------------------------------------- run

def update_improver_inputs():
    """Writes the inputs file. Returns False if it is missing or incomplete: the cursor
    must then stay where it is, and the agent is not started."""
    try:
        result = improver_inputs.write_improver_inputs(runner_state.PROJECT_DIR)
        if not result['incomplete']:
            return True
        # The cursor is fine here: the log names what failed, never a reset of counters.json.
        runner_status.write_log('Warning: improver not started: could not read {}'.format('; '.join(result['unread'])))
    except Exception as error:
        runner_status.write_log('Warning: improver not started: {}. If this repeats, delete .tgma/state/counters.json.'.format(
            str(error).rstrip('.')))
    return False


def get_unread_transcript_time(summary=''):
    """Where the next run starts reading sessions, when this run did not consume the whole
    window: after the last digest of the window's leading run that the summary names (none:
    where the window started). Nothing when every digest was read and no session waits for
    another run."""
    path = os.path.join(runner_state.STATE_DIR, 'improver-window.json')
    if not os.path.isfile(path):
        return None
    window = ps_compat.parse_json(ps_compat.read_all_text(path))
    resume = None
    all_named = True
    for session in ps_compat.as_list(ps_compat.get_member(window, 'sessions')):
        if ps_compat.to_text(ps_compat.get_member(session, 'Name')) not in summary:
            all_named = False
            break
        resume = ps_compat.get_member(session, 'Time')
    if all_named and not ps_compat.is_true(ps_compat.get_member(window, 'more')):
        return None
    if not ps_compat.is_true(resume):
        resume = ps_compat.get_member(window, 'from')
    # The window holds UTC ticks (100 ns), a time here holds microseconds: rounded up, so
    # that the session read last is not newer than the cursor and is not read again.
    ticks = int(resume) if ps_compat.is_true(resume) else 0
    return datetime.datetime(1, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(microseconds=-(-ticks // 10))


def write_improver_lint(worktree=''):
    """The config lint, on the files the agent will work on. Returns the findings written
    to lint.txt, so that the comparison after the run does not read a file the agent can
    edit."""
    findings = []
    try:
        findings = get_improver_lint(worktree)
        text = '\n'.join(findings)
        if not findings:
            text = 'No finding.'
    except Exception:
        text = 'The lint failed: nothing was checked.'
    wt_state = kit.state_dir(worktree)
    os.makedirs(wt_state, exist_ok=True)
    runner_status.write_utf8_file(os.path.join(wt_state, 'lint.txt'), text + '\n')
    return findings


def keep_throughput_history(worktree='', state_dir=''):
    """Copies throughput-history.md that the agent wrote in its worktree back to the main
    state folder, before the worktree goes: the file is how a refused step is remembered."""
    source = os.path.join(kit.state_dir(worktree), 'improver', 'throughput-history.md')
    if os.path.isfile(source):
        target = os.path.join(state_dir, 'improver')
        os.makedirs(target, exist_ok=True)
        shutil.copy2(source, target)


def invoke_improver_agent(backend=None, prompt='', worktree='', log_base=''):
    """Runs the improver headless on 'backend' in 'worktree'. Returns 'code', 'is_error',
    'quota', 'result' and 'json'."""
    role = runner_native.get_opt(runner_native.get_opt(runner_state.CONFIG, 'roles', None), 'improver', None)
    configured_model = runner_native.get_opt(role, 'model', 'opus')
    effort = runner_ticket_setup.get_role_effort(role, 'improver', 'high')
    max_turns = ps_compat.to_int(runner_native.get_opt(role, 'maxTurns', 60))

    if backend['kind'] == 'agy':
        settings = new_improver_settings(configured_model, worktree)
        os.environ['TGMA_UNATTENDED'] = '1'
        try:
            res = backends.invoke_backend_agy(backend, 'improver', backends.add_shell_rules(prompt), worktree, configured_model, effort, settings)
        finally:
            os.environ.pop('TGMA_UNATTENDED', None)
        runner_status.write_utf8_file(log_base + '.json', ps_compat.to_text(res['out']))
        runner_status.write_log('Improver on {}: exit {}, turns {}'.format(
            backends.format_backend(backend, configured_model), res['code'], _number(res['turns'])))
        quota = False
        report = res['report']
        if res['is_error']:
            quota = backends.register_backend_failure(
                backend, '{} {}'.format(ps_compat.to_text(report), ps_compat.to_text(res['out'])), None)
        return {'code': res['code'], 'is_error': res['is_error'], 'quota': quota, 'result': report, 'json': None}

    model = backends.get_backend_model(backend, configured_model)
    settings = new_improver_settings(model, worktree)
    claude_args = ['-p', backends.add_shell_rules(prompt), '--output-format', 'json', '--permission-mode', 'dontAsk',
                   '--settings', settings, '--model', model, '--effort', effort,
                   '--max-turns', str(max_turns), '--agent', 'tgma:improver']
    claude_args += ['--plugin-dir', runner_ticket_setup.resolve_plugin_dir(
        ps_compat.to_text(runner_native.get_opt(runner_state.CONFIG, 'pluginDir', '')))]

    os.environ['TGMA_UNATTENDED'] = '1'
    try:
        res = backends.invoke_backend_claude(backend, claude_args, worktree)
    finally:
        os.environ.pop('TGMA_UNATTENDED', None)
    runner_status.write_utf8_file(log_base + '.json', res.out)
    if res.err:
        runner_status.write_utf8_file(log_base + '.stderr.txt', res.err)

    json = None
    try:
        json = ps_compat.parse_json(res.out)
    except Exception:
        pass
    result_text = ps_compat.to_text(runner_native.get_opt(json, 'result', ''))
    subtype = ps_compat.to_text(runner_native.get_opt(json, 'subtype', ''))
    is_error = (res.code != 0 or not ps_compat.is_true(json) or ps_compat.is_true(runner_native.get_opt(json, 'is_error', False))
                or subtype.lower().startswith('error'))
    runner_status.write_log("Improver on {}: exit {}, subtype '{}', turns {}, {}".format(
        backends.format_backend(backend, model), res.code, subtype, _number(runner_native.get_opt(json, 'num_turns', '?')),
        backends.format_cost(backend, model, _number(runner_native.get_opt(json, 'total_cost_usd', '?')))))
    quota = False
    if is_error:
        error_text = '{} {}'.format(result_text, res.err)
        if not ps_compat.is_true(json):
            error_text += ' {}'.format(res.out)
        quota = backends.register_backend_failure(backend, error_text, runner_native.get_opt(json, 'api_error_status', None))
    return {'code': res.code, 'is_error': is_error, 'quota': quota, 'result': result_text, 'json': json}


def invoke_improver(gate_epic=0):
    """Returns 'done', 'blocked', 'error', 'quota' or 'skipped'. gate_epic: the milestone
    epic whose gate passed (the retrospective, gate.py), 0 otherwise."""
    global IMPROVER_DELIVERED
    backend = backends.select_backend(backends.get_role_floor('improver'))
    if not backend:
        runner_status.write_log('Improver: due, but no backend at its floor is free.')
        return 'quota'

    base = runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')
    log_name = '{}-improver'.format(_local_stamp())
    log_base = os.path.join(runner_state.LOG_DIR, log_name)
    runner_status.write_log('Improver: due, starting.')
    runner_status.set_agent_status('improver', 'working', 'Gathering what is new on {}'.format(backend['name']))

    runner_native.invoke_git(['fetch', 'origin', '--prune'])
    # Before anything is read, so that events during the run count for the next one.
    cursor = agent_counters.new_agent_cursor()
    # Before the inputs: a flag set later stays for the next run.
    audit_flag = improver_inputs.audit_flag_path(runner_state.PROJECT_DIR)
    audit_due = os.path.isfile(audit_flag)
    if not update_improver_inputs():
        return 'skipped'

    # A temporary local branch: the ticket number, so the real branch, comes after the run.
    branch = 'tgma/improver'
    worktree = os.path.join(runner_state.WORKTREES_ROOT, 'improver')
    os.makedirs(runner_state.WORKTREES_ROOT, exist_ok=True)
    runner_ticket_setup.remove_worktree(worktree)
    outcome = 'error'
    IMPROVER_DELIVERED = False
    started = time.monotonic()
    run = None
    try:
        if not runner_ticket_setup.new_ticket_worktree(worktree, branch, base, 'origin/{}'.format(base), log_base):
            runner_status.write_log(
                'Warning: toolchain.install failed for the improver. Log: .tgma/state/logs/{}.install.log'.format(log_name))
        runner_ticket_setup.new_review_folder(worktree)
        wt_state = kit.state_dir(worktree)
        shutil.copy2(os.path.join(runner_state.STATE_DIR, 'improver-inputs.md'), wt_state)
        digest_dir = os.path.join(runner_state.STATE_DIR, 'improver')
        if os.path.isdir(digest_dir):
            shutil.copytree(digest_dir, os.path.join(wt_state, 'improver'), dirs_exist_ok=True)
        if audit_due:
            # The agent only reads inside its worktree: the kit it compares with goes there.
            for folder in ('agents', 'config', 'skills'):
                shutil.copytree(os.path.join(kit.PLUGIN_ROOT, folder), os.path.join(wt_state, 'kit', folder),
                                dirs_exist_ok=True)
        lint_before = write_improver_lint(worktree)
        memory = copy_improver_memory(os.path.join(wt_state, 'memory'))
        # Where kit issues are tracked, which in the development checkout is not the public
        # repository of plugin.json.
        kit_repository = kit.kit_issue_repository(runner_state.PROJECT_DIR)
        write_known_issues(os.path.join(wt_state, 'known-issues.md'), kit_repository)

        prompt = ('Unattended run. Follow the tgma improver instructions. You are on branch {} in a dedicated git worktree. '
                  'The kit repository is {}.'.format(branch, kit_repository))
        if gate_epic > 0:
            prompt += '\nGATE: epic #{}'.format(gate_epic)
        if kit.is_kit_repository(runner_state.PROJECT_DIR):
            prompt += ' This project is the kit repository itself (KIT-REPOSITORY-IS-PROJECT).'
        runner_status.set_agent_status('improver', 'working', 'Improving from what is new on {}'.format(backend['name']))
        run = invoke_improver_agent(backend, prompt, worktree, log_base)
        log_path = '.tgma/state/logs/{}.json'.format(log_name)
        if run['quota']:
            outcome = 'quota'
            return 'quota'
        if run['is_error']:
            runner_status.write_log('Improver: run failed. Log: {}'.format(log_path))
            try:
                block_triage.invoke_block_triage('improver', 0, run['result'], run['json'], '', '', log_path)
            except Exception as error:
                runner_status.write_log('Warning: could not classify the failed improver run: {}'.format(error))
            outcome = 'error'
            return 'error'
        if not _STATUS_DONE.search(run['result']):
            runner_status.write_log('Improver: blocked. Log: {}'.format(log_path))
            try:
                block_triage.invoke_block_triage('improver', 0, run['result'], run['json'], '', '', log_path)
            except Exception as error:
                runner_status.write_log('Warning: could not classify the blocked improver run: {}'.format(error))
            outcome = 'blocked'
            return 'blocked'

        keep_throughput_history(worktree, runner_state.STATE_DIR)
        if runner_native.invoke_git(['status', '--porcelain'], worktree).out:
            runner_native.add_leftover_changes(worktree, 'origin/{}'.format(base), ['-A'])
            if runner_native.invoke_git(['diff', '--cached', '--quiet'], worktree, allow_fail=True).code != 0:
                runner_native.invoke_git(['commit', '-m', 'Uncommitted changes left by the improver run'], worktree)
        commits = ps_compat.to_int(runner_native.invoke_git(['rev-list', '--count', 'origin/{}..HEAD'.format(base)], worktree).out)
        issues = read_kit_issues(os.path.join(wt_state, 'kit-issues'))
        invalid = [issue for issue in issues if issue['invalid']]
        for issue in invalid:
            runner_status.write_log("Warning: improver: kit issue {} has no '# title' line or no body.".format(issue['name']))
        issues = [issue for issue in issues if not issue['invalid']]
        project_issues = read_kit_issues(os.path.join(wt_state, 'project-issues')) if audit_due else []
        lost = [issue for issue in project_issues if issue['invalid']]
        for issue in lost:
            runner_status.write_log("Warning: improver: ticket {} has no '# title' line or no body.".format(issue['name']))
        project_issues = [issue for issue in project_issues if not issue['invalid']]

        title = 'Workflow improvements'
        summary = ''
        if commits > 0:
            title_line = _TITLE_LINE.search(run['result'])
            if title_line:
                title = ps_compat.trim(title_line.group(1)).replace('"', "'")
            summary = ps_compat.trim(_MARKER_LINES.sub('', run['result']))
            if not summary:
                summary = '(no summary)'
            try:
                test_improver_committed_paths(worktree, base)
            except Exception as error:
                runner_status.write_log('Warning: improver blocked before push: {}'.format(error))
                outcome = 'blocked'
                return 'blocked'
            diff_res = runner_native.invoke_git(['-c', 'core.quotepath=false', 'diff', '--no-color', '--no-ext-diff',
                                                 '--no-textconv', '--no-renames', 'origin/{}..HEAD'.format(base)], worktree)
            if diff_res.code != 0:
                runner_status.write_log('Warning: improver blocked before push: could not read diff for secret scan.')
                outcome = 'blocked'
                return 'blocked'
            secret_kind = find_improver_secret(diff_res.out)
            if not secret_kind:
                secret_kind = find_improver_secret(summary)
            if secret_kind:
                runner_status.write_log(
                    'Warning: improver blocked before push: potential {} found in diff or summary.'.format(secret_kind))
                outcome = 'blocked'
                return 'blocked'
        for issue in issues + project_issues:
            secret_kind = find_improver_secret(issue['title'])
            if not secret_kind:
                secret_kind = find_improver_secret(issue['body'])
            if secret_kind:
                runner_status.write_log('Warning: improver blocked before filing an issue: potential {} found in {}.'.format(
                    secret_kind, issue['name']))
                outcome = 'blocked'
                return 'blocked'

        pushed = True
        if commits > 0:
            checks = get_improver_checks(worktree, base, lint_before)
            pushed = publish_improvement_pr(worktree, base, 'Improver: {}'.format(title), summary, checks)
        publish_kit_issues(issues, kit_repository)
        publish_project_issues(project_issues)
        # The full audit runs once. A failure above, or a lost ticket, leaves it due.
        if audit_due and not lost:
            _remove_file(audit_flag)
        # Removals from shared memory that waited for the other improvers.
        shared_memory.apply_pending(test_improver_memory_path, test_through_link)
        # Memory goes only once what replaces it is on GitHub.
        if pushed and not invalid and (commits > 0 or issues):
            update_improver_memory(memory)
        else:
            runner_status.write_log('Improver: Claude memory left as it is.')
        runner_status.write_log('Improver: done ({} commit(s), {} kit issue(s)).'.format(commits, len(issues)))
        outcome = 'done'
        return 'done'
    finally:
        runner_ticket_setup.remove_worktree(worktree)
        runner_native.invoke_git(['branch', '-D', branch], allow_fail=True)
        runner_status.set_agent_last_run('improver', 0, outcome, None, time.monotonic() - started,
                                         '.tgma/state/logs/{}.json'.format(log_name))
        # A run that delivered resets the counters. A blocked or failed one that delivered nothing
        # keeps its window, up to the maximum in a row, and is not retried before the next runner
        # start. A quota stop leaves everything for the next start.
        if outcome != 'quota':
            try:
                keep = False
                if not IMPROVER_DELIVERED and outcome in ('blocked', 'error'):
                    failed_runs = agent_counters.register_agent_failure('improver')
                    if failed_runs < agent_counters.MAX_FAILED_RUNS:
                        keep = True
                        runner_status.write_log('Improver: {} run {} of {}, its window is kept for a later run.'.format(
                            outcome, failed_runs, agent_counters.MAX_FAILED_RUNS))
                    else:
                        runner_status.write_log(
                            'Improver: {} runs in a row without a delivery, the window is skipped.'.format(failed_runs))
                if not keep:
                    agent_counters.reset_agent_counters('improver', cursor)
                    if outcome == 'done' and run:
                        resume = get_unread_transcript_time(run['result'])
                        if resume:
                            agent_counters.set_agent_transcript_time('improver', resume)
                            runner_status.write_log('Improver: sessions after {} were not read, the next run starts there.'.format(
                                resume.strftime('%Y-%m-%d %H:%M:%SZ')))
            except Exception as error:
                runner_status.write_log('Warning: could not update the improver counters: {}'.format(error))


def invoke_improver_step(gate_epic=0):
    """Runs the improver. A failure never stops the runner. Returns the outcome of
    invoke_improver."""
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: would start the improver.')
        return 'skipped'
    try:
        outcome = invoke_improver(gate_epic)
    except Exception as error:
        runner_status.write_log('Improver: runner error: {}'.format(error))
        try:
            block_triage.invoke_block_triage('improver', 0, str(error))
        except Exception as failure:
            runner_status.write_log('Warning: could not classify the failed improver run: {}'.format(failure))
        outcome = 'error'
    if outcome == 'done':
        runner_status.set_agent_status('improver', 'idle', 'Waiting for new events')
    elif outcome == 'skipped':
        runner_status.set_agent_status('improver', 'idle', 'Inputs could not be gathered: see runner.log')
    elif outcome == 'quota':
        runner_status.set_agent_status('improver', 'paused', 'Backend quota reached: waiting for the reset')
    else:
        runner_status.set_agent_status('improver', 'stopped', 'Last run {}: see runner.log'.format(outcome))
    return outcome
