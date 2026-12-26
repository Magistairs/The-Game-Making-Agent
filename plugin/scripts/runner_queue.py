"""Which ready issue comes next (trust, dependencies, conflict risk, claims), and its
ticket file.

Shapes other modules read:
- get_next_issue: {'issue', 'priority', 'held', 'created', 'base'} and, with route,
  'floor' and 'backend' (a backend of backends.get_backends, read by its 'name').
- get_lane_context: {'work': [{'number', 'files'[, 'kind']}], 'backends': [names]}.
- resolve_ticket_base: {'base', 'error'}.
- get_ticket_holds: {number: aware UTC datetime}.
"""
import collections
import contextlib
import datetime
import graphlib
import json
import os
import re
import time

import backends
import block_triage
import gh_cache
import gh_lib
import kit
import pr_issue
import ps_compat
import runner_merge
import runner_native
import runner_state
import runner_status
import runner_test_check
import runner_ticket_run
import runner_ticket_setup
import sibling_hold
import toolchain_files
import triage_rule
import trust

# An in-progress issue without any claim is left alone until it has had no update for this
# long: an interactive session works on its issue without a claim (docs/ticket-lifecycle.md).
UNCLAIMED_IN_PROGRESS_GRACE_HOURS = 24
# Issues the claim step found no longer ready: this run does not pick them again.
NOT_READY_ISSUES = {}
# True once gh refused the blockedBy field of its issue list: not asked again.
NO_BLOCKED_BY = None
# "<pr>@<updatedAt>" -> whether a human wrote on that PR (get_feedback_iterations).
FEEDBACK_CACHE = None
# The status entries found by get_transient_stopped_entry, by name.
TRANSIENT_STOPPED = None
# number -> {'label', 'expires_at'} (get_issue_status_label).
ISSUE_STATUS_CACHE = None
# 'owner/repo#n' -> {'state', 'expires_at'} (get_cross_state).
CROSS_STATE_CACHE = {}
CROSS_STATE_MINUTES = 5
# Whether the last routed pick passed a ticket over for want of a backend.
ROUTING_BLOCKED = None
# First blocker of each waiting ready ticket of the last pick ("<number>" -> number, or
# 'owner/repo#n' when only other repositories hold it).
WAITING_ON = None
# The idle text when the last pick passed new tickets over for maxOpenPrs, else ''.
OPEN_PRS_WAIT = None
# Why the last pick passed over the first ticket that can start here later ('' if none), and
# whether it met one that another lane holds (get_idle_reason).
PASSED_OVER = ''
CLAIMED_ELSEWHERE = False
# The waiting ready tickets of the last pick that a ticket which never starts holds (get_stuck_tickets).
STUCK_TICKETS = None
# The statuses of an open ticket that never starts by itself.
STUCK_STATUSES = ('accepted', 'proposed', 'discuss', 'icebox', 'blocked')

_UTC = datetime.timezone.utc
_SPACES = re.compile(r'\s+')
_BACKTICKS = re.compile(r'`([^`\s]+)`')
# The text of the '## Acceptance criteria' section, up to the next # or ## heading.
_CRITERIA = re.compile(r'^##[ \t]+Acceptance criteria\b[^\n]*\n(.*?)(?=^#{1,2}[ \t]|\Z)',
                       re.IGNORECASE | re.MULTILINE | re.DOTALL)
_BLOCKQUOTE = re.compile(r'^[ \t]*>.*$', re.MULTILINE)
_CRITERION = re.compile(r'^[ \t]*- \[ \].*$', re.MULTILINE)
_BASE_LINE = re.compile(r'^[ \t]*Part of #\d+\.[ \t]*\r?\n[ \t]*Base:[ \t]*([^\r\n]*?)[ \t]*(\r?\n|$)')


def reset():
    """Forgets what a run keeps in memory (the tests)."""
    global NOT_READY_ISSUES, NO_BLOCKED_BY, FEEDBACK_CACHE, TRANSIENT_STOPPED
    global ISSUE_STATUS_CACHE, ROUTING_BLOCKED, WAITING_ON, OPEN_PRS_WAIT, STUCK_TICKETS
    global PASSED_OVER, CLAIMED_ELSEWHERE
    PASSED_OVER = ''
    CLAIMED_ELSEWHERE = False
    CROSS_STATE_CACHE.clear()
    STUCK_TICKETS = None
    NOT_READY_ISSUES = {}
    NO_BLOCKED_BY = None
    FEEDBACK_CACHE = None
    TRANSIENT_STOPPED = None
    ISSUE_STATUS_CACHE = None
    ROUTING_BLOCKED = None
    WAITING_ON = None
    OPEN_PRS_WAIT = None


def _text(value):
    return ps_compat.to_text(value)


def _first_number(text):
    """The first word of a claim file as a process id (Int32.TryParse): 0 when it is none."""
    words = _SPACES.split(text)
    return kit.parse_int32(words[0] if words else '') or 0


def _issue_files(folder):
    """The 'issue-*' files of a folder, by name (Get-ChildItem -Filter 'issue-*' -File)."""
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    found = []
    for name in names:
        prefix = name[:6].lower() if os.name == 'nt' else name[:6]
        if prefix == 'issue-' and os.path.isfile(os.path.join(folder, name)):
            found.append(name)
    return found


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------------- trusted text

def test_trusted_author(item=None):
    """True if a REST issue, comment or review was written by a trusted author."""
    association = _text(runner_native.get_opt(item, 'author_association', '')).lower()
    return association in [str(name).lower() for name in runner_state.TRUSTED_ASSOCIATIONS]


def test_trusted_text(item=None):
    """True if the body of a REST issue, comment or review is trusted human text: a trusted
    author and no agent-text marker (trust.py)."""
    return trust.test_trusted_text(item, runner_state.TRUSTED_ASSOCIATIONS)


_EXIT_CRITERIA = re.compile(r'^##\s+Exit criteria[^\S\n]*$(.*?)(?=^##\s|\Z)', re.IGNORECASE | re.MULTILINE | re.DOTALL)


def get_exit_criteria(body=''):
    """The text of the "## Exit criteria" section of an issue body (heading case ignored),
    None without one. An issue with the section is a milestone epic."""
    match = _EXIT_CRITERIA.search(body or '')
    return match.group(1).strip() if match else None


def get_issue_data(number=0):
    return runner_native.invoke_gh_json(['api', 'repos/{{owner}}/{{repo}}/issues/{}'.format(number)])


ISSUES_WITH_AUTHORS_QUERY = (
    'query($owner: String!, $repo: String!, $endCursor: String) { repository(owner: $owner, name: $repo) {'
    ' issues(first: 100, after: $endCursor, STATES orderBy: {field: CREATED_AT, direction: DESC}) {'
    ' nodes { number title state body authorAssociation labels(first: 100) { nodes { name } } }'
    ' pageInfo { hasNextPage endCursor } } } }')
# How long this process reuses the list: the milestone gate takes the one the tracker step read.
ISSUES_MEMORY_SECONDS = 60


def get_issues_with_authors(open_only=False, use_memory=True):
    """The issues of the repository (open_only: the open ones), newest first, at most
    kit.GH_LIST_LIMIT, as gh issue list gives them (number, title, state, body, labels as
    [{'name': ...}]) plus author_association, as the REST API names it. One GraphQL query per 100
    issues: gh issue list has no author association, and reading it issue by issue through REST
    cost one request per issue per loop. The answer decides trust, so it is read on GitHub and
    kept only in this process's memory, ISSUES_MEMORY_SECONDS (use_memory=False: read again)."""
    key = ('issues-with-authors', os.path.abspath(runner_state.PROJECT_DIR or '.'), bool(open_only))
    kept = gh_cache.recall(key, ISSUES_MEMORY_SECONDS) if use_memory else None
    if kept is not None:
        return [dict(issue) for issue in kept]
    query = ISSUES_WITH_AUTHORS_QUERY.replace('STATES ', 'states: OPEN, ' if open_only else '')
    issues = []
    cursor = ''
    while len(issues) < int(kit.GH_LIST_LIMIT):
        arguments = ['api', 'graphql', '-F', 'owner={owner}', '-F', 'repo={repo}', '-f', 'query=' + query]
        if cursor:
            arguments += ['-f', 'endCursor=' + cursor]
        res = runner_native.invoke_gh(arguments + ['--jq', '.data.repository.issues'])
        page = json.loads(str(res.out or '{}') or '{}')
        for node in runner_native.get_opt(page, 'nodes', None) or []:
            labels = runner_native.get_opt(runner_native.get_opt(node, 'labels', None), 'nodes', None) or []
            issues.append({'number': node.get('number'), 'title': node.get('title'), 'state': node.get('state'),
                           'body': node.get('body'), 'labels': labels,
                           'author_association': node.get('authorAssociation') or ''})
        info = runner_native.get_opt(page, 'pageInfo', None) or {}
        cursor = str(runner_native.get_opt(info, 'endCursor', '') or '')
        if not runner_native.get_opt(info, 'hasNextPage', False) or not cursor:
            break
    issues = issues[:int(kit.GH_LIST_LIMIT)]
    gh_cache.remember(key, issues)
    return [dict(issue) for issue in issues]


def block_untrusted_issue(number=0, association='', agent_text=False):
    """An issue that is not trusted text (untrusted author, or agent-written text under a
    trusted account) is never implemented: block it and say why, once."""
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: would skip and block #{} (author association: {}).'.format(number, association))
        return
    kind = 'agent-written text' if agent_text else 'untrusted author'
    runner_status.write_log('Issue #{}: skipped, {} (author association: {}).'.format(number, kind, association))
    marker = runner_state.UNTRUSTED_MARKER
    explained = [comment for comment in runner_native.invoke_gh_list('repos/{{owner}}/{{repo}}/issues/{}/comments'.format(number))
                 if test_trusted_author(comment) and kit.has_marker(_text(runner_native.get_opt(comment, 'body', '')), marker)]
    cause = ('holds unchecked agent-written text (it carries an agent-text marker)' if agent_text
             else 'was not opened by an owner, member or collaborator of the repository')
    if not explained:
        runner_native.add_issue_comment(number, marker + '\ntgma runner: this issue {}, so no agent will implement it as it is. Triage must rewrite it as a new internal ticket that links this one.'.format(cause))
    runner_native.set_issue_status(number, 'status:blocked')
    reason = ('This issue holds agent-written text' if agent_text else 'This issue was not opened by a trusted author')
    reason += ': triage must rewrite it as an internal ticket.'
    block_triage.invoke_block_triage('runner', number, reason, None, 'human', reason)


def get_open_pr(branch=''):
    """The open PR of a branch of this repository. A fork can use the same branch name: ignore it."""
    prs = ps_compat.as_list(runner_native.invoke_gh_json(
        ['pr', 'list', '--state', 'open', '--head', branch, '--json', 'number,url,isCrossRepository']))
    for pr in prs:
        if pr and not ps_compat.is_true(runner_native.get_opt(pr, 'isCrossRepository')):
            return pr
    return None


def get_ticket_pr(number):
    """The open PR of a ticket's branch, or None."""
    return get_open_pr(kit.ticket_branch(number)) or None


def format_ticket_entry(item=None, detail=''):
    login = runner_native.get_opt(runner_native.get_opt(item, 'user', None), 'login', 'unknown')
    date = runner_native.get_opt(item, 'created_at', runner_native.get_opt(item, 'submitted_at', ''))
    return '### {} ({}), {}{}\n\n{}\n'.format(
        _text(login), _text(runner_native.get_opt(item, 'author_association')), _text(date), detail,
        ps_compat.trim(_text(runner_native.get_opt(item, 'body'))))


def write_ticket_file(number=0, open_pr=None):
    """Writes the only ticket text the implementer reads: title, body and comments of trusted
    authors, plus the PR conversation for an iteration. Returns the file's path."""
    get_opt = runner_native.get_opt
    issue = get_issue_data(number)
    # The author was checked when the issue was picked; never write an untrusted body.
    if not test_trusted_text(issue):
        raise kit.KitError('Issue #{} is not trusted text (untrusted author or agent-written).'.format(number))

    repo = 'repos/{owner}/{repo}'
    sections = [('Issue comments', runner_native.invoke_gh_list('{}/issues/{}/comments'.format(repo, number)))]
    if open_pr:
        pr = ps_compat.to_int(get_opt(open_pr, 'number'))
        # A review without text (a bare approval, or only line comments) says nothing here.
        # A pending review is not submitted yet.
        reviews = [review for review in runner_native.invoke_gh_list('{}/pulls/{}/reviews'.format(repo, pr))
                   if ps_compat.trim(_text(get_opt(review, 'body'))) and _text(get_opt(review, 'state')).lower() != 'pending']
        sections.append(('Pull request #{} conversation'.format(pr), runner_native.invoke_gh_list('{}/issues/{}/comments'.format(repo, pr))))
        sections.append(('Pull request #{} reviews'.format(pr), reviews))
        sections.append(('Pull request #{} review comments'.format(pr), runner_native.invoke_gh_list('{}/pulls/{}/comments'.format(repo, pr))))

    left_out = 0
    comments = []
    for title, items in sections:
        comments.append('## {}\n'.format(title))
        trusted = [item for item in items if test_trusted_text(item)]
        left_out += len(items) - len(trusted)
        if not trusted:
            comments.append('None.\n')
        for item in trusted:
            detail = ''
            if ps_compat.is_true(get_opt(item, 'state', None)):
                detail = ', {}'.format(_text(item['state']))
            if ps_compat.is_true(get_opt(item, 'path', None)):
                detail = ', on {} line {}'.format(_text(item['path']), _text(get_opt(item, 'line', get_opt(item, 'original_line', '?'))))
            comments.append(format_ticket_entry(item, detail))

    body = _text(get_opt(issue, 'body'))
    # A child ticket often points to its parent for shared content (a table, the plan): the
    # implementer cannot fetch it, so the parent's body comes along when it is trusted.
    parent = []
    parent_number = triage_rule.get_parent_number(body)
    if parent_number is not None:
        parent_issue = get_issue_data(parent_number)
        if parent_issue and test_trusted_text(parent_issue):
            parent = ['## Parent issue #{}: {}\n'.format(parent_number, _text(get_opt(parent_issue, 'title'))),
                      format_ticket_entry(parent_issue, '')]

    # The implementer cannot run gh to check a 'Depends on' line: say which are closed. Only
    # the number, title and labels of a trusted author's issue, read from the API, come along.
    resolved = []
    for dep in triage_rule.get_local_dependencies(body):
        if dep == number:
            continue
        try:
            dep_issue = get_issue_data(dep)
        except Exception:
            continue
        if not dep_issue or _text(get_opt(dep_issue, 'state')).lower() != 'closed' or not test_trusted_author(dep_issue):
            continue
        dep_labels = ', '.join(name for name in ps_compat.label_names(dep_issue) if name)
        resolved.append('- #{}: {} (closed; labels: {})'.format(
            dep, _SPACES.sub(' ', _text(get_opt(dep_issue, 'title'))), dep_labels or 'none'))
    if resolved:
        parent += ['## Resolved dependencies\n',
                   'All dependencies listed here are already closed, and their work is merged on the base branch. Do not try to check them with gh.\n',
                   '\n'.join(resolved) + '\n']
    closed = [reference for reference in triage_rule.get_cross_dependencies(body) if get_cross_state(reference) == 'closed']
    if closed:
        parent += ['## Closed dependencies in other repositories\n',
                   'Do not try to check them with gh.\n',
                   '\n'.join('- {} (closed)'.format(reference) for reference in closed) + '\n']

    header = [
        '# Issue #{}: {}\n'.format(number, _text(get_opt(issue, 'title'))),
        'Only text written by trusted authors ({}) is in this file.'.format(', '.join(runner_state.TRUSTED_ASSOCIATIONS)),
        'Comments left out because their author is not trusted: {}.\n'.format(left_out),
        'Type label: {}\n'.format(', '.join(name for name in ps_compat.label_names(issue) if name.lower().startswith('type:'))),
        '## Body\n',
        format_ticket_entry(issue, ''),
    ] + parent
    os.makedirs(runner_state.TICKETS_DIR, exist_ok=True)
    path = os.path.join(runner_state.TICKETS_DIR, 'issue-{}.md'.format(number))
    runner_status.write_utf8_file(path, '\n'.join(header + comments))
    runner_status.write_log('Issue #{}: ticket file written to {} ({} comment(s) left out).'.format(number, path, left_out))
    return path


# ---------------------------------------------------------------- next issue

def test_dependency_done(number=''):
    """One issue's state (block_triage). A dependency that cannot be read counts as open.
    MERGED covers a pull request number."""
    res = runner_native.invoke_gh(['issue', 'view', str(number), '--json', 'state'], allow_fail=True)
    if res.code != 0:
        return False
    try:
        state = _text(ps_compat.get_member(ps_compat.parse_json(res.out), 'state'))
    except ValueError:
        return False
    return state.upper() in ('CLOSED', 'MERGED')


def _read_issues(command, fields):
    """The issues of a `gh issue <command>` with the JSON 'fields', and blockedBy (GitHub's
    native blocked-by relation) when gh and the host provide it."""
    global NO_BLOCKED_BY
    arguments = ['issue'] + command + ['--json']
    if not NO_BLOCKED_BY:
        res = runner_native.invoke_gh(arguments + ['{},blockedBy'.format(fields)], allow_fail=True)
        if res.code == 0:
            return ps_compat.as_list(json.loads(res.out)) if res.out else []
        if not re.search('blockedBy', '{} {}'.format(res.err, res.out), re.IGNORECASE):
            raise kit.KitError('gh issue {} failed with exit code {}. {} {}'.format(command[0], res.code, res.err, res.out))
        NO_BLOCKED_BY = True
    return ps_compat.as_list(runner_native.invoke_gh_json(arguments + [fields]))


def get_ready_issues(fields=''):
    """The open status:ready issues (_read_issues): one call for the whole list, newest first,
    so a list cut at GH_LIST_LIMIT lacks the oldest tickets."""
    return _read_issues(['list', '--state', 'open', '--label', 'status:ready', '--limit', kit.GH_LIST_LIMIT], fields)


def get_unlisted_iterations(fields='', prs=None, listed=None, open_items=None):
    """The open status:ready issues of the ticket PRs 'prs' (get_ticket_prs) whose number is not
    in 'listed' (_read_issues): one call for each, so at most one per open PR."""
    found = []
    for number in ps_compat.unique([pr['issue'] for pr in prs]):
        names = [name.lower() for name in ps_compat.label_names(open_items.get(number))]
        if number not in listed and 'status:ready' in names:
            found += _read_issues(['view', str(number)], fields)
    return found


def get_open_items():
    """The open issues and pull requests (REST: body, author_association), by number. One
    read per pick tells the trust of every ready issue and which dependencies are open."""
    items = {}
    for item in runner_native.invoke_gh_list('repos/{owner}/{repo}/issues'):
        if item:
            items[ps_compat.to_int(runner_native.get_opt(item, 'number'))] = item
    return items


def get_cross_state(reference=''):
    """The state of 'owner/repo#n' ('open', 'closed', or '' when it cannot be read: it counts
    as open), kept CROSS_STATE_MINUTES."""
    now = kit.utc_now()
    entry = CROSS_STATE_CACHE.get(reference)
    if not entry or now >= entry['expires_at']:
        res = runner_native.invoke_gh(gh_lib.issue_state_arguments(reference), allow_fail=True)
        entry = {'state': res.out.strip().lower() if res.code == 0 else '',
                 'expires_at': now + datetime.timedelta(minutes=CROSS_STATE_MINUTES)}
        CROSS_STATE_CACHE[reference] = entry
    return entry['state']


def get_open_dependencies(issue=None, open=None):
    """Dependencies come from 'Depends on #12.' and 'Depends on owner/repo#12.' lines in the
    body and from the blockedBy of get_ready_issues. Returns those still open: the numbers
    (texts) in 'open' (get_open_items, read here if not given), then the 'owner/repo#n' that
    are not closed. A number not in 'open' is closed, merged, or no issue."""
    get_opt = runner_native.get_opt
    body = _text(get_opt(issue, 'body'))
    cross = [reference for reference in triage_rule.get_cross_dependencies(body) if get_cross_state(reference) != 'closed']
    numbers = [str(number) for number in triage_rule.get_local_dependencies(body)]
    # The native relation counts for this repository only: another one's numbers mean nothing here.
    repo_url = re.sub(r'\d+$', '', _text(get_opt(issue, 'url'))).lower()
    blockers = get_opt(issue, 'blockedBy', None)
    for node in ps_compat.as_list(get_opt(blockers, 'nodes', blockers)):
        if not ps_compat.is_true(node) or not ps_compat.is_true(get_opt(node, 'number')):
            continue
        url = get_opt(node, 'url')
        if not ps_compat.is_true(url) or _text(url).lower().startswith(repo_url):
            numbers.append(_text(node['number']))
    numbers = ps_compat.unique(numbers)
    if not numbers:
        return cross
    if open is None:
        open = get_open_items()
    return [number for number in numbers if int(number) in open] + cross


def test_owner_ticket(issue=None):
    """True for a ticket the owner does by hand: status:accepted with needs:human. Neither a
    status:blocked one nor a milestone epic (get_exit_criteria)."""
    names = ps_compat.label_names(issue)
    return (ps_compat.has_text(names, 'status:accepted') and ps_compat.has_text(names, block_triage.NEEDS_HUMAN_LABEL)
            and not ps_compat.has_text(names, 'status:blocked')
            and get_exit_criteria(_text(runner_native.get_opt(issue, 'body'))) is None)


def get_owner_ticket_waits(issue, open_numbers, read_state):
    """The open dependencies of an owner ticket (test_owner_ticket), as '#n' or 'owner/repo#n':
    until they close, it does not wait for the human. [] for any other issue, and for an
    untrusted author, whose body is not read. 'open_numbers': the open issues and PRs.
    'read_state' gives the state of an 'owner/repo#n'."""
    if not test_owner_ticket(issue) or not trust.test_trusted_association(issue):
        return []
    body = _text(runner_native.get_opt(issue, 'body'))
    own = ps_compat.to_int(runner_native.get_opt(issue, 'number'))
    return (['#{}'.format(number) for number in triage_rule.get_local_dependencies(body) if number in open_numbers and number != own]
            + [reference for reference in triage_rule.get_cross_dependencies(body) if read_state(reference) != 'closed'])


# ---------------------------------------------------------------- conflict risk

def get_ticket_paths(body='', files=None):
    """The files a ticket body names: text in backticks with an extension, never a folder or
    a glob, blockquoted lines left out. With 'files' (those of the base branch), only a real
    or planned one counts: a path among them, or the bare name of exactly one of them, or a
    missing one that a '- [ ]' line names (to create)."""
    body = _BLOCKQUOTE.sub('', body or '')
    paths = _backticked_paths(body)
    if files is None:
        return paths
    planned = {path.lower() for line in _CRITERION.findall(body) for path in _backticked_paths(line)}
    exact = {file.lower() for file in files}
    names = collections.Counter(file.split('/')[-1] for file in exact)
    kept = []
    for path in paths:
        key = path.lower()
        count = int(key in exact) if '/' in key else names[key]
        if count == 1 or (count == 0 and key in planned):
            kept.append(path)
    return kept


def _backticked_paths(text):
    paths = []
    for match in _BACKTICKS.finditer(text):
        path = match.group(1).replace('\\', '/')
        if re.search(r'^(-|\$|https?:|\.\./)|[:#<>()=,;|]', path, re.IGNORECASE):
            continue
        # Only files count: a folder (docs/, plugin/scripts) or a glob never holds a ticket back.
        if any(character in path for character in '*?[') or path.endswith('/'):
            continue
        path = re.sub(r'^\./', '', path)
        if re.search(r'(^|/)[^/]*\.[A-Za-z][A-Za-z0-9]{0,7}$', path):
            paths.append(path)
    return paths


def test_paths_overlap(a='', b=''):
    """True if two file paths name the same file. A path without a folder is a bare file
    name: it matches the file of that name anywhere."""
    if a.lower() == b.lower():
        return True
    if '/' not in a and b.split('/')[-1].lower() == a.lower():
        return True
    if '/' not in b and a.split('/')[-1].lower() == b.lower():
        return True
    return False


def get_worktree_changed_files(worktree='', base=''):
    """The files a running ticket changes so far: its worktree against its base, uncommitted
    and untracked files included."""
    if not os.path.isdir(worktree):
        return []
    files = []
    for arguments in (['diff', '--name-only', '--merge-base', 'origin/{}'.format(base)],
                      ['ls-files', '--others', '--exclude-standard']):
        res = runner_native.invoke_git(arguments, work_dir=worktree, allow_fail=True)
        if res.code == 0:
            files += [line for line in re.split(r'\r?\n', _text(res.out)) if ps_compat.trim(line)]
    return ps_compat.unique(files)


def get_lane_context():
    """The work that can conflict with a new ticket, and the backends other lanes use. Work
    is one entry per ticket another live run works on (its 'number' and the live diff of its
    worktree as 'files'; its claim's backend goes to 'backends'). An open PR is not work: the
    runner merges the base branch into it before each iteration. Read once per pick."""
    work = []
    used = []
    base = _text(runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main'))
    claims = runner_state.CLAIMS_DIR
    if os.path.isdir(claims):
        for name in _issue_files(claims):
            suffix = re.sub('^issue-', '', name, flags=re.IGNORECASE)
            if not re.match(r'^\s*[+-]?[0-9]+\s*$', suffix):
                continue
            number = int(suffix)
            # False for the claim of this very process, or of a dead one.
            if not test_issue_claimed(number, quiet=True):
                continue
            parts = []
            try:
                parts = _SPACES.split(ps_compat.read_all_text(os.path.join(claims, name)))
            except OSError:
                pass
            # PID, time, backend, floor, base: '-' or nothing when not known.
            known = [parts[index] if len(parts) > index and parts[index] != '-' else '' for index in (2, 3, 4)]
            claim_base = known[2] or base
            # A review or merge claim protects the PR without treating its delivered diff as
            # an in-progress implementation. Old claims have no operation field.
            if len(parts) <= 5 or parts[5] == 'ticket':
                work.append({
                    'number': number,
                    'files': get_worktree_changed_files(os.path.join(runner_state.WORKTREES_ROOT, 'issue-{}'.format(number)), claim_base),
                })
            if known[0]:
                used.append(known[0])
    return {'work': work, 'backends': ps_compat.unique(used)}


def get_base_files(context, base=''):
    """The files of origin/<base>, read once per context. None when git cannot list them: no
    name is then left out."""
    cache = context.setdefault('base_files', {})
    if base not in cache:
        res = runner_native.invoke_git(['ls-tree', '-r', '-z', '--full-tree', '--name-only', 'origin/{}'.format(base)],
                                       allow_fail=True)
        cache[base] = [file for file in _text(res.out).split('\0') if file] if res.code == 0 else None
    return cache[base]


def get_named_paths(context, issue=None):
    """get_ticket_paths of an issue against the files of its base branch."""
    body = _text(runner_native.get_opt(issue, 'body'))
    if not get_ticket_paths(body):
        return []
    base = get_ticket_base_line(body) or ''
    if not base.startswith('proto/'):
        base = _text(runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main'))
    return get_ticket_paths(body, get_base_files(context, base))


def get_conflict_reason(issue=None, context=None):
    """Why a ticket must not start now, or None: a file its body names is changed by a ticket
    that runs in another lane, or reserved by a held ticket that comes before it (kind
    'held'). A body naming no file is never blocked."""
    number = ps_compat.to_int(runner_native.get_opt(issue, 'number'))
    others = [work for work in ps_compat.as_list(runner_native.get_opt(context, 'work')) if work['number'] != number]
    if not others:
        return None
    paths = get_named_paths(context, issue)
    for work in others:
        for path in paths:
            if not any(test_paths_overlap(path, file) for file in ps_compat.as_list(work.get('files'))):
                continue
            if work.get('kind') == 'held':
                return 'waits behind #{} ({})'.format(work['number'], path)
            return 'overlaps with #{} ({})'.format(work['number'], path)
    return None


def add_reservation(context=None, issue=None):
    """The files a ticket names are its own until it starts: no ticket after it in the queue
    takes them."""
    context['work'] = ps_compat.as_list(context.get('work')) + [{
        'number': ps_compat.to_int(runner_native.get_opt(issue, 'number')), 'kind': 'held',
        'files': get_named_paths(context, issue),
    }]


# ---------------------------------------------------------------- holds

def get_ticket_holds(ready=None, read_only=False):
    """A ticket the overlap rule skips keeps HOLDS_DIR/issue-<n>, since when it is held,
    until it starts or leaves the ready list. Returns that time (UTC) for the 'ready'
    numbers by number, and removes the others unless read_only."""
    ready = [int(number) for number in ps_compat.as_list(ready)]
    holds = {}
    folder = runner_state.HOLDS_DIR
    if not os.path.isdir(folder):
        return holds
    for name in _issue_files(folder):
        number = ps_compat.to_int(re.sub('^issue-', '', name, flags=re.IGNORECASE))
        path = os.path.join(folder, name)
        if number not in ready:
            if not read_only:
                _remove_quietly(path)
            continue
        # An unreadable file (another lane writes it) counts as no hold.
        try:
            since = kit.parse_time(_SPACES.split(ps_compat.trim(ps_compat.read_all_text(path)))[0])
        except OSError:
            since = None
        if since is not None:
            holds[number] = since
    return holds


def add_ticket_hold(number=0, hold=None):
    """Starts the hold of this ticket, unless it has one ('hold'). A dry run writes nothing."""
    if hold or runner_state.DRY_RUN:
        return
    try:
        os.makedirs(runner_state.HOLDS_DIR, exist_ok=True)
        now = kit.utc_now().astimezone(_UTC)
        # The round-trip form of .NET for a UTC time: 7 decimals and a Z.
        runner_status.write_utf8_file(os.path.join(runner_state.HOLDS_DIR, 'issue-{}'.format(number)),
                                      '{}.{:06d}0Z'.format(now.strftime('%Y-%m-%dT%H:%M:%S'), now.microsecond))
    except OSError as error:
        runner_status.write_log('Warning: could not record the hold of #{}: {}'.format(number, error))


def _tool_hold_file(number):
    return os.path.join(runner_state.TOOL_HOLDS_DIR, 'issue-{}'.format(number))


def add_tool_hold(number=0, until=None):
    """Keeps a ready ticket out of the queue until 'until': the quota of an external tool it
    needs is exhausted. Deleting TOOL_HOLDS_DIR/issue-<n> ends the hold."""
    os.makedirs(runner_state.TOOL_HOLDS_DIR, exist_ok=True)
    runner_status.write_utf8_file(_tool_hold_file(number), kit.format_time(until))


def get_tool_hold(number=0, read_only=False):
    """The end of the tool quota hold of a ticket, or None. A past one is removed unless
    read_only."""
    path = _tool_hold_file(number)
    try:
        until = kit.parse_time(ps_compat.trim(ps_compat.read_all_text(path)))
    except OSError:
        return None
    if until and until > kit.utc_now():
        return until
    if not read_only:
        _remove_quietly(path)
    return None


def _tool_hold_count_file(number):
    return os.path.join(runner_state.TOOL_HOLDS_DIR, 'count-{}'.format(number))


def count_tool_hold(number=0):
    """One more tool quota hold in a row for a ticket. Returns how many there are now."""
    path = _tool_hold_count_file(number)
    try:
        count = ps_compat.to_int(ps_compat.trim(ps_compat.read_all_text(path)))
    except OSError:
        count = 0
    os.makedirs(runner_state.TOOL_HOLDS_DIR, exist_ok=True)
    runner_status.write_utf8_file(path, str(count + 1))
    return count + 1


def clear_tool_hold_count(number=0):
    _remove_quietly(_tool_hold_count_file(number))


def test_tool_hold_pending():
    """True if a ticket waits for a tool quota: a later start goes on with it."""
    folder = runner_state.TOOL_HOLDS_DIR
    if not os.path.isdir(folder):
        return False
    return any(get_tool_hold(re.sub('^issue-', '', name), read_only=True) for name in _issue_files(folder))


# maxOpenPrs when the config has none: past it, only iterations of open PRs start.
DEFAULT_MAX_OPEN_PRS = 20


def get_open_pr_overlap(issue, base, prs, context):
    """The first open PR on this base that touches a file the ticket names."""
    number = ps_compat.to_int(runner_native.get_opt(issue, 'number'))
    comparable = [pr for pr in prs if pr.get('baseRefName') == base
                  and kit.ticket_branch_number(pr.get('headRefName', '')) != number]
    if not comparable:
        return None
    paths = get_named_paths(context, issue)
    if not paths:
        return None
    cache = context.setdefault('open_pr_paths', {})
    for pr in comparable:
        pr_number = pr['number']
        if pr_number not in cache:
            try:
                cache[pr_number] = gh_lib.get_pr_changed_paths(pr_number, runner_state.PROJECT_DIR)
            except (OSError, kit.KitError, ValueError):
                cache[pr_number] = set()
        for path in paths:
            if any(test_paths_overlap(path, changed) for changed in cache[pr_number]):
                return pr_number, path
    return None


def get_open_branch_prs(fields=''):
    """Open pull requests whose head branches belong to this repository."""
    prs = runner_native.invoke_gh_json(['pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT,
                                        '--json', fields])
    return [pr for pr in ps_compat.as_list(prs) if pr and not ps_compat.is_true(pr.get('isCrossRepository'))]


def get_ticket_prs(prs=None):
    """The open PRs of this repository's ticket branches (tgma/issue-<n>), each with its
    issue number in 'issue'."""
    get_opt = runner_native.get_opt
    if prs is None:
        prs = get_open_branch_prs('number,headRefName,isCrossRepository,updatedAt,body')
    found = []
    for pr in prs:
        number = runner_merge.get_issue_number_from_branch(get_opt(pr, 'headRefName'))
        if number > 0:
            pr = dict(pr)
            pr['issue'] = number
            found.append(pr)
    return found


def get_max_open_prs():
    """maxOpenPrs of the config: a whole number of 0 or more, 0 for no limit, else the default."""
    value = runner_native.get_opt(runner_state.CONFIG, 'maxOpenPrs', None)
    if isinstance(value, bool):
        return DEFAULT_MAX_OPEN_PRS
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    if value is not None:
        runner_status.write_log("Warning: maxOpenPrs '{}' is not a whole number of 0 or more. Using {}.".format(
            value, DEFAULT_MAX_OPEN_PRS))
    return DEFAULT_MAX_OPEN_PRS


def get_feedback_iterations(ready=None, prs=None):
    """The ready issues that are iterations of an open PR on which a human wrote. The answer
    for a PR is kept until the PR changes (updatedAt): its comments are not read again at
    each pick. 'prs' is get_ticket_prs, read here when not given."""
    global FEEDBACK_CACHE
    ready = [int(number) for number in ps_compat.as_list(ready)]
    found = []
    if not ready:
        return found
    if not FEEDBACK_CACHE:
        FEEDBACK_CACHE = {}
    get_opt = runner_native.get_opt
    if prs is None:
        prs = get_ticket_prs()
    for pr in ps_compat.as_list(prs):
        number = pr['issue']
        if number not in ready:
            continue
        key = '{}@{}'.format(_text(get_opt(pr, 'number')), _text(get_opt(pr, 'updatedAt')))
        if key not in FEEDBACK_CACHE:
            FEEDBACK_CACHE[key] = runner_test_check.test_human_feedback_since(pr['number'], '2000-01-01T00:00:00Z')
        if FEEDBACK_CACHE[key]:
            found.append(number)
    return found


# ---------------------------------------------------------------- balance

def get_failing_criteria():
    """The exit criteria that fail in the latest balance measure (the rows of
    balance_measure.py). The fun proxies are reported only, so they are left out."""
    record = kit.read_json(kit.project_path(runner_state.PROJECT_DIR, 'state', 'balance', 'criteria.json'), None)
    return [row for row in ps_compat.as_list(runner_native.get_opt(record, 'criteria', None))
            if row['status'] == 'failing' and not row.get('fun')]


def test_balance_ticket(issue=None, failing=None):
    """True for a type:tweak whose body names, in backticks, the metric of one of the
    'failing' criteria (`metric` or `metric >= 9`), whoever filed it."""
    if 'type:tweak' not in [name.lower() for name in ps_compat.label_names(issue)]:
        return False
    body = _text(runner_native.get_opt(issue, 'body'))
    return any(re.search(r'`\s*' + re.escape(row['metric']) + r'(?=[\s`<>=≤≥])', body) for row in ps_compat.as_list(failing))


# ---------------------------------------------------------------- prototype base

def get_ticket_base_line(body=''):
    """The text after the 'Base:' line of an issue body, or None without one. Only the second
    line counts, right after 'Part of #<n>.' (the header triage writes), and
    case-sensitively: a prose line elsewhere never blocks a ticket."""
    match = _BASE_LINE.search(body or '')
    return match.group(1) if match else None


def resolve_ticket_base(issue=None):
    """The branch a ticket starts from and its PR targets: baseBranch, or the prototype
    branch of its Base line. 'error' says why that line cannot be used: only a proto/<slug>
    branch that exists on origin can."""
    result = {'base': _text(runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main')), 'error': ''}
    line = get_ticket_base_line(_text(runner_native.get_opt(issue, 'body')))
    if line is None:
        return result
    shown = line.replace('`', "'")
    if not re.search(r'^proto/[a-z0-9][a-z0-9-]*$', line):
        result['error'] = 'its line `Base: {}` does not name a prototype branch `proto/<slug>` (lowercase letters, digits and hyphens).'.format(shown)
        return result
    res = runner_native.invoke_git(['ls-remote', '--heads', 'origin', 'refs/heads/{}'.format(line)], allow_fail=True)
    if res.code != 0:
        raise kit.KitError('Could not list the branches of origin. {}'.format(res.err))
    if not ps_compat.trim(_text(res.out)):
        result['error'] = 'the branch `{}` of its `Base:` line does not exist on origin.'.format(line)
        return result
    result['base'] = line
    return result


def block_ticket_base(number=0, reason=''):
    """A ticket whose Base line cannot be used never starts: block it and say why."""
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: would block #{}: {}'.format(number, reason))
        return
    runner_status.write_log('Issue #{}: blocked, {}'.format(number, reason))
    runner_native.set_issue_status(number, 'status:blocked')
    runner_native.add_issue_comment(number, 'tgma runner: not started, because {} Fix the `Base:` line or create the branch, then set `status:ready` again.'.format(reason))
    block_triage.invoke_block_triage('runner', number, 'Not started: {}'.format(reason), None, 'human', 'Not started: {}'.format(reason))


def get_criteria_toolchain_file(body=''):
    """The first toolchain file that the '## Acceptance criteria' of a ticket body name on
    its own, or ''. The implementer may not edit it (block_triage.get_protected_toolchain_file),
    so a run could only end blocked. A whole configured command only runs the file, unless
    the command is the file's path and nothing else."""
    section = _CRITERIA.search(body or '')
    if not section:
        return ''
    files = block_triage.get_protected_toolchain_file(runner_state.PROJECT_DIR)
    if not files:
        return ''
    text = section.group(1).replace('\\', '/')
    paths = {file.lower() for file in files}
    commands = toolchain_files.get_toolchain_command(json.dumps(runner_state.CONFIG))
    # Longest first: a command may start with a shorter one.
    for command in sorted(commands, key=len, reverse=True):
        command = command.replace('\\', '/').strip()
        if command and command.lower() not in paths:
            words = r'\s+'.join(re.escape(word) for word in command.split())
            text = re.sub(r'(?<![\w./-])' + words + r'(?![\w/-]|\.\w)', ' ', text, flags=re.IGNORECASE)
    for file in files:
        # An interpreter call of the file only runs it: 'python3 tools/test.py', 'bash tools/test.sh'.
        text = re.sub(r'(?<![\w./-])(?:python3?|py(?:\s+-3)?|bash|sh)\s+(?:\./)?' + re.escape(file)
                      + r'(?![\w/-]|\.\w)', ' ', text, flags=re.IGNORECASE)
    for file in files:
        # The whole path: 'tools/test.py' is neither 'test.py' nor 'tools/test.pyc'. A bare
        # word such as 'test' (from './test') is prose unless written `test` or ./test.
        name = re.escape(file)
        bare = not re.search(r'[/.]', file)
        pattern = r'(?<![\w./-])(?:\./|res://)' +('' if bare else '?') + name + r'(?![\w/-]|\.\w)'
        if bare:
            pattern += '|`' + name + '`'
        if re.search(pattern, text, re.IGNORECASE):
            return file
    return ''


def block_toolchain_ticket(number=0, file=''):
    """A ticket whose acceptance criteria name a toolchain file never starts: block it for
    you, without a run."""
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: would block #{}: its acceptance criteria name {}.'.format(number, file))
        return
    reason = 'Not started: the acceptance criteria name the toolchain file {}, which the implementer cannot edit.'.format(file)
    runner_status.write_log('Issue #{}: blocked. {}'.format(number, reason))
    runner_native.set_issue_status(number, 'status:blocked')
    runner_native.add_issue_comment(number, (
        'tgma runner: not started, because the acceptance criteria name the toolchain file `{}`, which the '
        'implementer cannot edit. Make that change in an interactive session. If the ticket does not change the '
        'file, remove its name from the criteria (a whole configured command that only runs it may stay). Then '
        'remove `needs:human` and set `status:ready` again.').format(file))
    block_triage.invoke_block_triage('runner', number, reason, None, 'human', reason)


def get_reviewed_proto_tip(number=0, base=''):
    """The SHA of the fetched prototype branch 'base' if it may be run. '' if a commit that it
    adds to baseBranch (first parent) is neither the merge of a pull request into it nor a clean
    merge of baseBranch, or if the check could not complete: the ticket is then blocked (a dry
    run only logs). The caller uses the SHA, not the branch name, which a fetch can move."""
    config_base = _text(runner_native.get_opt(runner_state.CONFIG, 'baseBranch', 'main'))
    try:
        tip = runner_native.invoke_git(['rev-parse', 'origin/{}'.format(base)]).out.strip()
        commits = runner_native.invoke_git(
            ['rev-list', '--first-parent', 'origin/{}..{}'.format(config_base, tip)]).out.split()
        # The runner itself pushes clean merges of baseBranch, with no pull request.
        unreviewed = [sha[:7] for sha in commits if not runner_native.get_merging_prs(sha, base)
                      and not runner_native.get_clean_merge_parent(sha, config_base)]
        if not unreviewed:
            return tip
        reason = ('`origin/{}` holds commits that neither a merged pull request into it nor a clean merge of `{}` '
                  'brought: {}.').format(base, config_base, ', '.join(unreviewed))
        fix = 'Take them off `{}`, bring them back through a pull request into it'.format(base)
    except Exception as error:
        # The pause flag ended a GitHub rate limit wait: nothing was checked, nothing is blocked.
        if runner_native.GH_WAIT_PAUSED:
            raise
        runner_status.write_log('Warning: could not check origin/{}: {}'.format(base, error))
        reason = 'the commits of `origin/{}` could not be checked (see runner.log).'.format(base)
        fix = 'Check the access to GitHub'
    if runner_state.DRY_RUN:
        runner_status.write_log('Dry run: would block #{}: {}'.format(number, reason))
        return ''
    runner_status.write_log('Issue #{}: blocked, {}'.format(number, reason))
    runner_native.set_issue_status(number, 'status:blocked')
    runner_native.add_issue_comment(number, (
        'tgma runner: nothing was installed or run, because {} {}, then set `status:ready` again.').format(reason, fix))
    block_triage.invoke_block_triage('runner', number, 'Not started: {}'.format(reason), None, 'human',
                                     'Not started: {}'.format(reason))
    return ''


def _is_base_merge(item, base):
    """True for the ticket that merges the base branch into the prototype branch 'base'
    ("Merge <base> into <branch>", a suffix may follow)."""
    return bool(re.match(r'Merge \S+ into {}(?![\w-])'.format(re.escape(base)), _text(runner_native.get_opt(item, 'title')),
                         re.IGNORECASE))


def get_base_merge(base='', open_issues=None):
    """The open ticket of a trusted author that merges the base branch into the prototype
    branch 'base', whatever its status: (its number, or 0 without one, the numbers it does not
    hold). It holds every other child of the prototype, except the tickets it depends on itself,
    directly or not. 'open_issues' is the REST list of open issues."""
    items = {ps_compat.to_int(runner_native.get_opt(item, 'number')): item for item in ps_compat.as_list(open_issues)
             if item and test_trusted_author(item) and not runner_native.get_opt(item, 'pull_request', None)}
    merges = sorted(number for number, item in items.items() if _is_base_merge(item, base))
    free = set(merges)
    pending = list(merges)
    while pending:
        body = _text(runner_native.get_opt(items.get(pending.pop()), 'body'))
        found = set(triage_rule.get_local_dependencies(body)) - free
        free.update(found)
        pending.extend(found)
    return (merges[0] if merges else 0), free


def get_older_siblings(number=0, base='', open_issues=None):
    """The open issues of trusted authors with the same Base line as issue 'number', an
    older number and a status that means they will run or merge (ready, in-progress,
    in-review): the children of a prototype run one after another, oldest first.
    Explicit dependencies take precedence over sibling order. The ticket that merges the
    base into the prototype branch (_is_base_merge) waits for no sibling, and a ticket it
    depends on does not wait for those it holds (get_base_merge).
    'open_issues' is the REST list of open issues."""
    items = ps_compat.as_list(open_issues)
    for item in items:
        if item and ps_compat.to_int(runner_native.get_opt(item, 'number')) == number and _is_base_merge(item, base):
            return []
    _, free = get_base_merge(base, items)
    dependents = {}
    for item in items:
        if not item or not test_trusted_author(item) or runner_native.get_opt(item, 'pull_request', None):
            continue
        item_number = ps_compat.to_int(runner_native.get_opt(item, 'number'))
        for dependency in triage_rule.get_local_dependencies(_text(runner_native.get_opt(item, 'body'))):
            dependents.setdefault(dependency, set()).add(item_number)
    downstream = {number}
    pending = [number]
    while pending:
        found = dependents.get(pending.pop(), set()) - downstream
        downstream.update(found)
        pending.extend(found)
    older = []
    for item in items:
        if not item or ps_compat.is_true(runner_native.get_opt(item, 'pull_request', None)) or not test_trusted_author(item):
            continue
        if not any(name.lower() in ('status:ready', 'status:in-progress', 'status:in-review') for name in ps_compat.label_names(item)):
            continue
        item_number = ps_compat.to_int(runner_native.get_opt(item, 'number'))
        if number in free and item_number not in free:
            continue
        if item_number < number and item_number not in downstream and get_ticket_base_line(_text(runner_native.get_opt(item, 'body'))) == base:
            older.append(item_number)
    return older


# ---------------------------------------------------------------- claims

def get_claim_file(number=''):
    """The main run, its lanes and the slots may pick the same ticket: the first to create
    its claim file takes it. The file holds the PID, the time, and the backend, floor and
    base of the ticket ('-' when not known), with an operation field for reviews and merges:
    the other lanes read them (get_lane_context).
    A claim whose process is gone is stale.
    A key that is not a number names another claim: agent-<role> keeps a periodic agent to
    one run at a time (the maintenance lane)."""
    number = str(number)
    if re.search(r'^\d+$', number):
        return os.path.join(runner_state.CLAIMS_DIR, 'issue-{}'.format(number))
    return os.path.join(runner_state.CLAIMS_DIR, number)


def get_claim_label(number=''):
    """The name of a claim in the log: Issue #<n>, or the key of another claim."""
    number = str(number)
    if re.search(r'^\d+$', number):
        return 'Issue #{}'.format(number)
    return 'Claim {}'.format(number)


def _live_claim_owner(file):
    """PID of a live or still-being-written claim, -1 for a stale claim, None if gone."""
    try:
        owner = _first_number(ps_compat.read_all_text(file))
    except FileNotFoundError:
        return None
    except OSError:
        return 0
    if owner == os.getpid() or kit.process_alive(owner):
        return owner
    try:
        if owner == 0 and time.time() - os.path.getmtime(file) < 60:
            return 0
    except OSError:
        return None
    return -1


def test_issue_claimed(number='', quiet=False):
    """True if another live process holds the claim. Recheck stale claims under an OS lock
    so two lanes cannot both remove the old claim and delete its new owner's claim."""
    file = get_claim_file(number)
    owner = _live_claim_owner(file)
    if owner != -1:
        return owner is not None and owner != os.getpid()
    import runner
    try:
        descriptor = runner.open_run_lock(os.path.join(runner_state.STATE_DIR, 'stale-claims.lock'))
    except runner.LockHeld:
        return True
    try:
        owner = _live_claim_owner(file)
        if owner != -1:
            return owner is not None and owner != os.getpid()
        stale = _first_number(ps_compat.read_all_text(file))
        _remove_quietly(file)
        if not quiet:
            runner_status.write_log('{}: stale claim of process {} removed.'.format(get_claim_label(number), stale))
        return False
    except OSError:
        return True
    finally:
        os.close(descriptor)


def invoke_in_progress_recovery_step():
    """At start: an open status:in-progress issue that a dead run left behind goes back to
    status:ready, so that the next run continues on its branch. Dead means its claim's
    process is gone, or it has no claim and no update for UNCLAIMED_IN_PROGRESS_GRACE_HOURS.
    A claim held by a live process (a slot, another runner) is left alone. The labels are
    read again with 'gh issue view', since the list lags behind label changes. Returns how
    many issues it recovered. A failure only warns."""
    recovered = 0
    try:
        transient = get_transient_stopped_entry()
        issues = runner_native.invoke_gh_json(['issue', 'list', '--state', 'open', '--label', 'status:in-progress', '--limit', kit.GH_LIST_LIMIT, '--json', 'number'])
        for listed in ps_compat.as_list(issues):
            if not listed:
                continue
            number = ps_compat.to_int(runner_native.get_opt(listed, 'number'))
            had_claim = os.path.exists(get_claim_file(number))
            # Removes the claim of a dead process.
            if had_claim and test_issue_claimed(number, quiet=True):
                continue
            issue = runner_native.invoke_gh_json(['issue', 'view', str(number), '--json', 'state,labels,updatedAt'])
            labels = [name.lower() for name in ps_compat.label_names(issue)]
            if _text(runner_native.get_opt(issue, 'state')).upper() != 'OPEN' or 'status:in-progress' not in labels:
                continue
            target = 'status:ready'
            if had_claim:
                reason = 'the process that held its claim is gone'
            elif number in transient:
                # The last run of a lane ended on a quota or rate limit error: no grace. A
                # delivered PR means the work is done and only its label could not move.
                reason = 'its last run ended on a quota or rate limit error'
                if get_ticket_pr(number):
                    target = 'status:in-review'
            else:
                updated = kit.parse_time(runner_native.get_opt(issue, 'updatedAt'))
                if updated is None:
                    raise kit.KitError('Issue #{} has no update time.'.format(number))
                if (kit.utc_now() - updated).total_seconds() / 3600 < UNCLAIMED_IN_PROGRESS_GRACE_HOURS:
                    continue
                reason = 'it has no claim and no update for {} hours'.format(UNCLAIMED_IN_PROGRESS_GRACE_HOURS)
            runner_native.set_issue_status(number, target)
            if target == 'status:ready':
                where = 'the next run resumes its session when it can, else it continues on its branch'
            else:
                where = 'its pull request is delivered'
            runner_native.add_issue_comment(number, 'tgma runner: the run that had this issue in progress stopped before it ended ({}). Back to `{}`: {}.'.format(reason, target, where))
            runner_status.write_log('Warning: issue #{} was left in progress by a dead run ({}): back to {}.'.format(
                number, reason, re.sub('^status:', '', target)))
            recovered += 1
        # Only once every ticket was seen: after a gh failure the entries stay stopped, so the
        # next start still knows the error was transient.
        clear_transient_stopped_entry()
    except Exception as error:
        runner_status.write_log('Warning: could not recover the in-progress tickets of a dead run: {}'.format(error))
    return recovered


def get_transient_stopped_entry():
    """The lanes whose status entry is 'stopped' on a quota or rate limit error
    (set_agent_status with transient) and whose process is gone. Returns a dict of the
    ticket each error was on (from "Runner error on #N") to the entry's name, and keeps the
    entries in TRANSIENT_STOPPED for clear_transient_stopped_entry."""
    global TRANSIENT_STOPPED
    TRANSIENT_STOPPED = {}
    tickets = {}
    get_opt = runner_native.get_opt
    if not os.path.exists(runner_state.STATUS_FILE):
        return tickets
    try:
        doc = ps_compat.parse_json(ps_compat.read_all_text(runner_state.STATUS_FILE))
    except (OSError, ValueError):
        return tickets
    agents = get_opt(doc, 'agents', None)
    if not isinstance(agents, dict):
        return tickets
    for name, entry in agents.items():
        if _text(get_opt(entry, 'state', '')).lower() != 'stopped' or not ps_compat.is_true(get_opt(entry, 'transient', False)):
            continue
        try:
            pid = ps_compat.to_int(get_opt(entry, 'pid', 0))
        except ValueError:
            pid = 0
        if kit.process_alive(pid):
            continue
        TRANSIENT_STOPPED[name] = entry
        match = re.search(r'#(\d+)', _text(get_opt(entry, 'activity', '')))
        if match:
            tickets[int(match.group(1))] = name
    return tickets


def clear_transient_stopped_entry():
    """Writes the entries found by get_transient_stopped_entry as 'idle': the error stays in
    the activity and in the last run, the tray is no longer red."""
    global TRANSIENT_STOPPED
    stopped = TRANSIENT_STOPPED or {}
    for name in list(stopped):
        old = stopped[name]
        runner_status.AGENT_STATUS[name] = {
            'state': 'idle',
            'activity': 'Idle after a transient error ({})'.format(_text(runner_native.get_opt(old, 'activity'))),
            'since': runner_status.format_local_time(),
        }
        last_run = runner_native.get_opt(old, 'lastRun', None)
        if last_run:
            runner_status.AGENT_LAST_RUN[name] = last_run
        runner_status.write_log('Status of {}: stopped on a transient error that is gone, now idle.'.format(name))
    if stopped:
        runner_status.write_status_file()
    TRANSIENT_STOPPED = {}


def new_issue_claim(number='', backend='-', floor='-', base='-', kind='ticket'):
    """Creates the claim of this issue in one step (exclusive creation). False if another
    run holds it."""
    # An empty value would shift the fields of the file.
    backend = backend or '-'
    floor = floor or '-'
    base = base or '-'
    os.makedirs(runner_state.CLAIMS_DIR, exist_ok=True)
    if test_issue_claimed(number):
        return False
    file = get_claim_file(number)
    try:
        handle = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o666)
    except PermissionError:
        raise
    except OSError:
        return False
    with os.fdopen(handle, 'wb') as stream:
        record = '{} {} {} {} {}'.format(os.getpid(), runner_status.format_local_time(), backend, floor, base)
        if kind != 'ticket':
            record += ' ' + kind
        stream.write(record.encode('utf-8'))
    return True


def request_issue_claim(number=0, backend='-', floor='-', base='-'):
    """The claim step before a ticket starts: the claim file, then the labels read again,
    since the list of ready issues may be older than a ticket another lane has finished
    since. False, with the claim released, if the issue is closed, has another status label
    than status:ready, or cannot be read."""
    if not new_issue_claim(number, backend, floor, base):
        return False
    ready = False
    res = runner_native.invoke_gh(['issue', 'view', str(number), '--json', 'state,labels'], allow_fail=True)
    if res.code == 0:
        try:
            issue = ps_compat.parse_json(res.out)
            other = [name for name in ps_compat.label_names(issue)
                     if re.search('^status:[a-z]', name, re.IGNORECASE) and name.lower() != 'status:ready']
            ready = _text(runner_native.get_opt(issue, 'state')).upper() != 'CLOSED' and not other
        except ValueError:
            pass
    if not ready:
        remove_issue_claim(number)
        NOT_READY_ISSUES[number] = True
    else:
        # The ticket starts: its hold ends.
        _remove_quietly(os.path.join(runner_state.HOLDS_DIR, 'issue-{}'.format(number)))
    return ready


@contextlib.contextmanager
def claim_issue_work(number, backend='-', floor='-', base='-'):
    """Hold the issue (or a named project-wide operation) while working on it. A nested
    operation in the same process may use its caller's claim, but never releases it."""
    if not number:
        yield True
        return
    if runner_state.DRY_RUN:
        yield not test_issue_claimed(number, quiet=True)
        return
    file = get_claim_file(number)
    try:
        owned = _first_number(ps_compat.read_all_text(file)) == os.getpid()
    except OSError:
        owned = False
    if owned:
        yield True
        return
    acquired = new_issue_claim(number, backend, floor, base, kind='operation')
    try:
        yield acquired
    finally:
        if acquired:
            remove_issue_claim(number)


def remove_issue_claim(number=''):
    file = get_claim_file(number)
    try:
        if os.path.exists(file) and _SPACES.split(ps_compat.read_all_text(file))[0] == str(os.getpid()):
            os.remove(file)
    except OSError as error:
        runner_status.write_log('Warning: could not remove the claim ({}): {}'.format(get_claim_label(number), error))


def test_review_current(number, pr, head, required_label=None):
    """Recheck a listed review under its issue claim before starting a catch-up session."""
    get_opt = runner_native.get_opt
    try:
        issue = runner_native.invoke_gh_json(['issue', 'view', str(number), '--json', 'state,labels'])
        if not ps_compat.same_text(get_opt(issue, 'state', ''), 'OPEN') or not ps_compat.has_text(ps_compat.label_names(issue), 'status:in-review'):
            return False
        current = runner_native.invoke_gh_json(['pr', 'view', str(pr), '--json', 'state,headRefOid,labels'])
        return (ps_compat.same_text(get_opt(current, 'state', ''), 'OPEN')
                and ps_compat.same_text(get_opt(current, 'headRefOid', ''), head)
                and (not required_label or ps_compat.has_text(ps_compat.label_names(current), required_label)))
    except Exception as error:
        runner_status.write_log('Warning: PR #{}: could not check its review claim: {}'.format(pr, error))
        return False


def get_issue_status_label(number=0, ttl_seconds=30):
    """The GitHub status label of an issue (without the 'status:' prefix), cached for
    ttl_seconds. Returns '' if unreadable or without a status:* label (failures are not
    cached)."""
    global ISSUE_STATUS_CACHE
    if not ISSUE_STATUS_CACHE:
        ISSUE_STATUS_CACHE = {}
    now = kit.utc_now()
    entry = ISSUE_STATUS_CACHE.get(number)
    if entry and now < entry['expires_at']:
        return _text(entry['label'])
    res = runner_native.invoke_gh(['issue', 'view', str(number), '--json', 'labels'], allow_fail=True)
    if res.code != 0 or not res.out:
        return ''
    status = ''
    try:
        issue = ps_compat.parse_json(res.out)
    except ValueError:
        return ''
    for label in ps_compat.label_names(issue):
        if label.lower().startswith('status:'):
            status = label[len('status:'):]
            break
    ISSUE_STATUS_CACHE[number] = {'label': status, 'expires_at': now + datetime.timedelta(seconds=ttl_seconds)}
    return status


def approval_blockers(numbers, waiting, prs):
    """Find a blocking PR for every ready ticket, following dependency chains."""
    targets = {pr['issue']: pr['number'] for pr in prs}
    graph = {n: ps_compat.as_list(waiting.get(str(n))) for n in numbers}
    if any(not deps for deps in graph.values()):
        return set()
    # Every leaf must be a presentable PR. A cycle stays blocked even after approval.
    leaves = {dep for deps in graph.values() for dep in deps if dep not in graph}
    if not leaves.issubset(targets):
        return set()
    try:
        graphlib.TopologicalSorter(graph).prepare()
    except graphlib.CycleError:
        return set()
    return {targets[n] for n in leaves}


def record_approval_wait(roots):
    import runner_notifications
    key = 'approval-wait'
    if roots:
        try:
            ready = {pr['number'] for pr in runner_notifications.get_prs_to_present()}
        except Exception:
            return
        if not roots.issubset(ready):
            roots = set()
    previous = runner_status.read_skip_logs().get(key, '')
    message = 'Waiting for approval: ' + ', '.join('PR #{}'.format(n) for n in sorted(roots)) if roots else ''
    if previous == message:
        return
    if previous:
        runner_status.write_log('Approval wait ended.')
    runner_status.write_skip_log(key, message)
    for n in roots:
        if 'PR #{}'.format(n) not in previous.split(': ')[-1].split(', '):
            runner_notifications.send_notification('yourTurn', 'Runner stalled. Review PR #{} to unblock tickets.'.format(n))


def get_no_ticket_summary():
    """The idle status text when no ticket can start: 'No ready ticket', or the root blocker
    at the head of the wait chain for the first ready ticket ('Waiting on #181 (in-review)'),
    or the open PRs that hold new tickets back."""
    waiting = WAITING_ON
    if not waiting:
        return OPEN_PRS_WAIT or 'No ready ticket'
    current = int(list(waiting)[0])
    visited = []
    while str(current) in waiting and current not in visited:
        visited.append(current)
        current = waiting[str(current)]
    if isinstance(current, str):
        return 'Waiting on {}'.format(current)
    if str(current) in waiting:
        cycle = visited[visited.index(current):] + [current]
        return 'Waiting on #{} (dependency cycle {})'.format(
            current, ' -> '.join('#{}'.format(number) for number in cycle))
    status = get_issue_status_label(current)
    if status:
        return 'Waiting on #{} ({})'.format(current, status)
    return 'Waiting on #{}'.format(current)


def get_idle_reason():
    """Why the last pick left a ticket lane free, in a few words for the tray: the first
    ready ticket that waits, else the ones other lanes hold, else no ready ticket."""
    if runner_status.test_draining():
        return 'drain: no new work'
    if PASSED_OVER:
        return PASSED_OVER
    return 'ready tickets claimed by other lanes' if CLAIMED_ELSEWHERE else 'no ready ticket'


def get_stuck_tickets(waiting, open_items):
    """The waiting ready tickets whose wait chain (waiting: ready number -> first blocker)
    ends on an open ticket that never starts by itself (STUCK_STATUSES): a list of
    {'number', 'title', 'url', 'blocker', 'status'}. A chain that ends on a ready, in-progress
    or in-review ticket, on a closed one, on another repository, or loops back on itself is
    not listed."""
    stuck = []
    for key in waiting:
        current = waiting[key]
        visited = {int(key)}
        while str(current) in waiting and current not in visited:
            visited.add(current)
            current = waiting[str(current)]
        item = open_items.get(current)
        if str(current) in waiting or not item:
            continue
        status = ''
        for label in ps_compat.label_names(item):
            if label.lower().startswith('status:'):
                status = label[len('status:'):].lower()
                break
        if status not in STUCK_STATUSES:
            continue
        own = open_items.get(int(key)) or {}
        stuck.append({'number': int(key), 'title': _text(runner_native.get_opt(own, 'title')),
                      'url': _text(runner_native.get_opt(own, 'html_url')), 'blocker': current, 'status': status})
    return stuck


def get_next_issue(read_only=False, route=False):
    """The first ready issue, from a trusted author and whose dependencies are all closed, or
    closed by the issue's own open PR.
    While balance criteria fail, their tickets come first (test_balance_ticket). An iteration of an open PR (a conflict resolution, a fix, feedback) comes before any
    ticket without one, so that what is in review merges before new work opens; with
    maxOpenPrs or more open ticket PRs, only iterations start. Then by priority (an iteration
    with human feedback counts as high), then the longest held, then age. A child of a prototype (Base line) also waits for the ticket that
    merges the base branch into its prototype (get_base_merge) and for the older children of the same branch, and one whose Base line cannot be used is blocked; the result has its 'base'.
    A ticket that risks a conflict is skipped (get_conflict_reason), and reserves its files
    against the tickets after it. Blocks the untrusted ones it passes over, unless
    read_only, which changes nothing on GitHub. With route, only an issue that a backend at
    its floor can take now: the result then has its 'floor' and 'backend', the first ticket
    that fits a backend no other lane uses, else the first that fits any, and
    ROUTING_BLOCKED says if one was passed over for want of a backend."""
    global ROUTING_BLOCKED, WAITING_ON, OPEN_PRS_WAIT, STUCK_TICKETS, PASSED_OVER, CLAIMED_ELSEWHERE
    get_opt = runner_native.get_opt
    ROUTING_BLOCKED = False
    PASSED_OVER = ''
    CLAIMED_ELSEWHERE = False
    OPEN_PRS_WAIT = ''
    # First blocker of each waiting ready ticket (ready number -> blocker number), in queue order.
    WAITING_ON = {}
    # Read once, at the first ticket that passes the dependency checks.
    context = None
    fallback = None
    overlap_fallback = None
    picked = None

    def prefer(candidate, overlap):
        nonlocal overlap_fallback
        if not overlap:
            return True
        if overlap_fallback is None:
            overlap_fallback = candidate, overlap
        return False
    # How many ready tickets this pick passed over, by kind of reason.
    skipped = {}
    # The fixed keyword of each ready ticket passed over, logged when the pick finds none.
    why = {}

    def skip(kind, reason):
        global PASSED_OVER
        skipped[kind] = skipped.get(kind, 0) + 1
        why[number] = kind.lower().replace(' ', '-')
        PASSED_OVER = PASSED_OVER or reason

    # GitHub reads do not grow with the ready tickets or their dependencies: the ready list, the
    # open PRs, then every open issue and PR (trust, dependencies, prototype siblings) in one
    # read, and the iterations that the ready list lacks.
    fields = 'number,title,labels,createdAt,body,url'
    issues = ps_compat.as_list(get_ready_issues(fields))
    if len(issues) >= int(kit.GH_LIST_LIMIT) and not read_only:
        runner_status.write_log('Warning: the list of ready issues reached its limit ({}): the oldest new tickets may be missing.'.format(
            kit.GH_LIST_LIMIT))
    open_prs = get_open_branch_prs('number,headRefName,isCrossRepository,updatedAt,body,baseRefName')
    prs = get_ticket_prs(open_prs)
    open_items = get_open_items() if issues or prs else {}
    listed = [ps_compat.to_int(get_opt(issue, 'number')) for issue in issues]
    issues += get_unlisted_iterations(fields, prs, listed, open_items)
    numbers = [ps_compat.to_int(get_opt(issue, 'number')) for issue in issues]
    runner_status.clear_skip_logs('issue', numbers)
    runner_status.clear_skip_logs('reason', numbers)
    holds = get_ticket_holds(numbers, read_only=bool(read_only or runner_state.DRY_RUN))
    feedback = ps_compat.as_list(get_feedback_iterations(numbers, prs))
    with_pr = set(pr['issue'] for pr in prs)
    limit = get_max_open_prs()
    full = bool(limit) and len(prs) >= limit
    # A red base branch: its issue goes first, and the PRs that only fail its tests wait for it.
    red_base, red_held = runner_test_check.get_base_red_holds(open_items)
    same_cause = sibling_hold.get_held_tickets(issues, open_items, read_only=bool(read_only or runner_state.DRY_RUN))
    # Drain: only the iterations of open PRs, so no new work starts. After the holds above: a
    # ticket left aside keeps its place in the queue.
    if runner_status.test_draining():
        why.update((number, 'drain') for number in numbers if number not in with_pr)
        issues = [issue for issue in issues if ps_compat.to_int(get_opt(issue, 'number')) in with_pr]
    failing = get_failing_criteria()
    dependencies = {}
    ranked = []
    for issue in issues:
        names = [name.lower() for name in ps_compat.label_names(issue)]
        number = ps_compat.to_int(get_opt(issue, 'number'))
        priority = 1
        if 'priority:high' in names or number in feedback:
            priority = 0
        elif 'priority:low' in names:
            priority = 2
        held = holds.get(number) or datetime.datetime.max.replace(tzinfo=_UTC)
        created = kit.parse_time(get_opt(issue, 'createdAt'))
        if created is None:
            raise kit.KitError('Issue #{} has no creation time.'.format(number))
        ranked.append({'issue': issue, 'priority': priority, 'held': held, 'created': created,
                       'other': number != red_base, 'new': number not in with_pr})
    for candidate in sorted(ranked, key=lambda item: (item['other'], not test_balance_ticket(item['issue'], failing), item['new'],
                                                      item['priority'], item['held'], item['created'])):
        issue = candidate['issue']
        number = ps_compat.to_int(get_opt(issue, 'number'))
        new = candidate.pop('new')
        # Nothing merges before the red base is fixed: the open PR limit does not hold its issue.
        if not candidate.pop('other'):
            new = False
        # Too many PRs wait: they merge, or go back, before new work opens one more.
        if new and full:
            OPEN_PRS_WAIT = 'Waiting for {} open PRs to merge (maxOpenPrs {})'.format(len(prs), limit)
            skip('open PRs', 'waits for {} open PRs to merge'.format(len(prs)))
            runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: waits, {} PRs are open (maxOpenPrs {}).'.format(
                number, len(prs), limit))
            continue
        # Trust first: nothing in the body of an untrusted author is read, dependencies included.
        data = open_items.get(number)
        if not data:
            data = get_issue_data(number)
        if not test_trusted_text(data):
            why[number] = 'untrusted-author'
            if not read_only:
                block_untrusted_issue(number, _text(get_opt(data, 'author_association', 'unknown')),
                                      agent_text=test_trusted_author(data))
            continue
        # Another run (the main one, a lane or a slot) works on it, or has since the list was read.
        if test_issue_claimed(number):
            CLAIMED_ELSEWHERE = True
            # An open PR under review or merge holds the claim of its issue.
            why[number] = 'open-pr' if number in with_pr else 'claimed'
            continue
        if NOT_READY_ISSUES and number in NOT_READY_ISSUES:
            why[number] = 'label-mismatch'
            continue
        if number in red_held:
            WAITING_ON[str(number)] = red_base
            skip('red base', 'waits for #{}'.format(red_base))
            runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: waits, its PR only fails tests that fail on the base branch, see #{}.'.format(
                number, red_base))
            continue
        if number in same_cause:
            skip('same cause', '#{} is held: {}'.format(number, same_cause[number]))
            runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: held, its siblings were blocked by {}.'.format(
                number, same_cause[number]))
            continue
        until = get_tool_hold(number, read_only=bool(read_only or runner_state.DRY_RUN))
        if until:
            skip('tool quota', '#{} waits for a tool quota until {}'.format(number, until.astimezone().strftime('%H:%M')))
            runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: waits for an external tool quota until {}.'.format(
                number, until.astimezone().strftime('%Y-%m-%d %H:%M')))
            continue
        drawing_hold = runner_ticket_setup.agy_drawing_hold(issue)
        if drawing_hold:
            skip('drawing tools', '#{} waits: {}'.format(number, drawing_hold))
            runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: waits, {}.'.format(number, drawing_hold))
            continue
        toolchain_file = get_criteria_toolchain_file(_text(get_opt(issue, 'body')))
        if toolchain_file:
            why[number] = 'toolchain-file'
            if not read_only:
                block_toolchain_ticket(number, toolchain_file)
            continue
        # What the ticket's own open PR closes only closes after this iteration: it holds nothing.
        own_closes = [closed for pr in prs if pr['issue'] == number for closed in pr_issue.get_body_issue_numbers(pr)]
        open_dependencies = [dependency for dependency in get_open_dependencies(issue, open_items)
                             if '#' in dependency or int(dependency) not in own_closes]
        if not open_dependencies:
            base = resolve_ticket_base(issue)
            if base['error']:
                why[number] = 'base-branch'
                if not read_only:
                    block_ticket_base(number, base['error'])
                continue
            if base['base'].lower().startswith('proto/'):
                # It would start without what the base branch has and its prototype lacks.
                merge, free = get_base_merge(base['base'], list(open_items.values()))
                if merge and number not in free and merge not in own_closes:
                    WAITING_ON[str(number)] = merge
                    skip('base merge', 'waits for #{}'.format(merge))
                    runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: waits for #{}, which merges the base branch into {}.'.format(
                        number, merge, base['base']))
                    continue
                older = [sibling for sibling in get_older_siblings(number, base['base'], list(open_items.values()))
                         if sibling not in own_closes]
                if older:
                    WAITING_ON[str(number)] = int(sorted(older)[0])
                    skip('siblings', 'waits for #{}'.format(WAITING_ON[str(number)]))
                    runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: waits for the older children of {}: #{}.'.format(
                        number, base['base'], ', #'.join(str(sibling) for sibling in older)))
                    continue
                # A real run checks the tip in invoke_ticket; a dry run never gets there.
                if runner_state.DRY_RUN and not read_only:
                    runner_native.invoke_git(['fetch', 'origin', '--prune'])
                    if not get_reviewed_proto_tip(number, base['base']):
                        why[number] = 'base-branch'
                        continue
            # Conflict risk: its files overlap a ticket running in another lane, or a reservation.
            if context is None:
                context = get_lane_context()
            conflict = get_conflict_reason(issue, context)
            if conflict:
                match = re.search(r'#(\d+)', conflict)
                if match:
                    WAITING_ON[str(number)] = int(match.group(1))
                if not read_only:
                    add_ticket_hold(number, holds.get(number))
                skip('running', '#{} {}'.format(number, conflict.split(' (')[0]))
                runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: skipped, {}.'.format(number, conflict))
                add_reservation(context, issue)
                continue
            candidate['base'] = base['base']
            # Fix a red base first so the other PRs can be tested and merged.
            overlap = None if number == red_base else get_open_pr_overlap(issue, base['base'], open_prs, context)
            if not route:
                # A read-only look knows nothing of the backends: it keeps a backend wait.
                if not read_only:
                    runner_status.write_skip_log('issue-{}'.format(number), '')
                if prefer(candidate, overlap):
                    picked = candidate
                    break
                continue
            floor = backends.get_ticket_floor(issue)
            # A killed run's session resumes on its own backend only: the ticket waits for it.
            own = runner_ticket_run.get_resume_backend(number, floor)
            if own:
                if backends.test_backend_free(own):
                    runner_status.write_skip_log('issue-{}'.format(number), '')
                    candidate['floor'] = floor
                    candidate['backend'] = own
                    if prefer(candidate, overlap):
                        picked = candidate
                        break
                    continue
                add_reservation(context, issue)
                ROUTING_BLOCKED = True
                skip('backend', '#{} waits for {}'.format(number, own['name']))
                runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: waits for {}, to resume its interrupted session.'.format(number, own['name']))
                continue
            # A backend no other lane uses comes first. With none left (a single backend, or
            # all of them in use), the first ticket that fits any backend is the fallback.
            in_use = [str(name).lower() for name in ps_compat.as_list(context.get('backends'))]
            unused = [backend for backend in ps_compat.as_list(backends.get_backends()) if str(backend['name']).lower() not in in_use]
            excluded = []
            if unused:
                excluded = ps_compat.as_list(context.get('backends'))
            # agy runs only the tickets the human labelled backend:agy, and those run only on agy.
            agy_only = backends.test_agy_ticket(issue)
            if agy_only and not backends.test_agy_declared():
                skip('backend', '#{} waits for an agy backend'.format(number))
                runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: waits, labelled backend:agy but the config declares no agy backend.'.format(number))
                continue
            backend = backends.select_backend(floor, exclude_backends=excluded, agy_only=agy_only)
            if backend:
                runner_status.write_skip_log('issue-{}'.format(number), '')
                candidate['floor'] = floor
                candidate['backend'] = backend
                if prefer(candidate, overlap):
                    picked = candidate
                    break
                continue
            if excluded:
                backend = backends.select_backend(floor, agy_only=agy_only)
            if backend:
                runner_status.write_skip_log('issue-{}'.format(number), '')
                candidate['floor'] = floor
                candidate['backend'] = backend
                if not prefer(candidate, overlap):
                    continue
                if not fallback:
                    fallback = candidate
                # A held or high ticket passed over for another backend keeps its files.
                if holds.get(number) or candidate['priority'] == 0:
                    add_reservation(context, issue)
                continue
            if holds.get(number) or candidate['priority'] == 0:
                add_reservation(context, issue)
            ROUTING_BLOCKED = True
            skip('backend', '#{} waits for a free backend'.format(number))
            runner_status.write_skip_log('issue-{}'.format(number), ('Issue #{}: waits, no agy backend is free.'.format(number) if agy_only else
                'Issue #{}: waits, no backend of tier {} or above is free.'.format(number, floor)))
            continue
        dependencies[str(number)] = [d if '#' in d else int(d) for d in open_dependencies]
        first = open_dependencies[0]
        WAITING_ON[str(number)] = first if '#' in first else int(first)
        skip('deps', 'waits for {}'.format(triage_rule.format_dependency(first)))
        runner_status.write_skip_log('issue-{}'.format(number), 'Issue #{}: skipped, open dependencies: {}.'.format(
            number, ', '.join(triage_rule.format_dependency(dependency) + (
                ' (cannot be read, counts as open)' if '#' in dependency and not get_cross_state(dependency) else '')
                for dependency in open_dependencies)))
    if not (picked or fallback) and overlap_fallback:
        fallback, (pr_number, path) = overlap_fallback
        if not read_only:
            runner_status.write_log('Issue #{}: starting despite overlap with PR #{} ({}).'.format(
                fallback['issue']['number'], pr_number, path))
    # Only a pick that went through the whole queue knows them all.
    if not picked:
        STUCK_TICKETS = get_stuck_tickets(WAITING_ON, open_items)
    # A read-only look has no routing: its counts would differ from those of the real pick.
    if not read_only:
        summary = ''
        kinds = ('deps', 'base merge', 'siblings', 'running', 'backend', 'same cause', 'tool quota', 'drawing tools', 'open PRs',
                 'red base')
        parts = ['{} {}'.format(kind, skipped[kind]) for kind in kinds if skipped.get(kind)]
        if parts:
            summary = '{} skipped: {}.'.format(sum(skipped.values()), ', '.join(parts))
        runner_status.write_skip_log('summary', summary)
        # A lane that gets no ticket: why, per ready ticket, for the improver's idle time. A
        # ticket that starts forgets its reason, so that a later skip is logged again.
        found = picked or fallback
        if not runner_state.DRY_RUN:
            record_approval_wait(set() if found else approval_blockers(numbers, {**WAITING_ON, **dependencies}, prs))
        if found:
            runner_status.write_skip_log('reason-{}'.format(ps_compat.to_int(get_opt(found['issue'], 'number'))), '')
        else:
            for number, keyword in why.items():
                runner_status.write_skip_log('reason-{}'.format(number),
                                             'Issue #{}: not started, reason: {}.'.format(number, keyword))
    return picked or fallback
