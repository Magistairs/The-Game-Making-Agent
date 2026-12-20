"""The reviewer verdict of a run, the presentation of its PR, and the check of the review in
the transcript of the run.

A review is a dict: verdict ('approve' or 'changes-requested'), remarks, and after the
check type_mismatch, type_label_missing, from_reviewer, cross_review. A presentation is a
dict: summary (texts), gauges (name -> {value, reason}), sensitive ({path, change} items).
A review check is the dict of new_review_check, with 'carried' (a review) when a run that
changed no file keeps the stored approval.
"""
import os
import re

import generated_assets
import kit
import memory_dirs
import ps_compat
import runner_native
import runner_state
import runner_status
import runner_ticket_setup
import security_review
import sensitive_changes


def _rx(pattern, flags=0):
    return re.compile(pattern, flags)


# \p{Pd} of .NET: the dash punctuation of the Basic Multilingual Plane.
_DASHES = ('\\-\\u058a\\u05be\\u1400\\u1806\\u2010-\\u2015\\u2e17\\u2e1a\\u2e3a\\u2e3b\\u2e40\\u2e5d\\u301c\\u3030\\u30a0'
           '\\ufe31\\ufe32\\ufe58\\ufe63\\uff0d')
_LINE_BREAK = re.compile(r'\r?\n')
# A line such as ```code``` is inline code, not the start of a block.
_FENCE = _rx(r'^\s*(`{3,}(?=[^`]*$)|~{3,})(.*)$')
_HEADING = _rx(r'^ {0,3}#{1,2}\s')
_VERDICT_START = _rx(r'^ {0,3}[*_`]*VERDICT:')
_VERDICT_LINE = _rx(r'^\s*[*_`]*VERDICT:[*_`]*\s+[*_`]*(approve|changes-requested)[*_`.]*\s*$')
# Any separator after 'mismatch': ':' or a dash ('-', en dash, em dash...).
_TYPE_MISMATCH = _rx(r'^\s*[*_`]*TYPE:[*_`]*\s*[*_`]*mismatch\b[*_`]*\s*(?:[:' + _DASHES + r']\s*)?(.*?)[*_`]*\s*$')
_NEGATION = _rx(r"^(?:this\s+)?(?:is\s+)?(?:none|n/a|nothing to flag|no mismatch|not applicable|does not apply|doesn't apply)\s*(?:[.!]|$)",
                re.IGNORECASE)
_SPACES = _rx(r'\s+')
_REVIEWER_MARKER = _rx(r'<!--\s*/?tgma:reviewer\s*-->', re.IGNORECASE)
_PRESENTATION_MARKER = _rx(r'<!--\s*/?tgma:presentation\s*-->', re.IGNORECASE)
_PRESENTATION_HEADING = _rx(r'^ {0,3}#{1,2}\s+Presentation\s*$', re.IGNORECASE)
_PART = re.compile(r'^[*_]*(Summary|Gauges|Sensitive files)[*_]*:[*_]*$', re.IGNORECASE)
_BULLET = _rx(r'^[-*]\s+(\S.*)$')
_GAUGE = _rx('^(Complexity|Dependencies|Benefit|Risk):\\s*([1-5])\\s*[-:\u2013\u2014]\\s*(\\S.*)$', re.IGNORECASE)
_NONE = re.compile(r'^`?None`?\.?$', re.IGNORECASE)
_SENSITIVE = _rx(r'^`?([^`:]+?)`?:\s*(\S.*)$')
_STATE_FOLDER = re.compile(r'(^|/)\.tgma/state/', re.IGNORECASE)
_PARENT_FOLDER = re.compile(r'(^|/)\.\.(/|$)')
_REVIEWS_FOLDER = re.compile(r'\.tgma[/.]+state[/.]+reviews', re.IGNORECASE)
_HEREDOC = _rx(r'''(?ms)(?<!<)<<(?!<)-?[ \t]*(['"]?)(\w+)\1([^\n]*)\n.*?^[ \t]*\2[ \t]*\r?$''', re.IGNORECASE)
_HERE_STRING = re.compile(r'''(?s)@(['"])\r?\n.*?\r?\n\1@''')
_QUOTED = re.compile(r'''"(?:\\.|[^"\\])*"|'[^']*\'''')
_PLAIN_WORD = _rx(r'^[\w./\\:~$-]+$')
_GIT_CHANGE = _rx(
    r'(?<![\w.-])git(?:\.exe)?(?:\s+(?:-[cC]\s+\S+|--[\w-]+(?:=\S+)?|-[pP]))*\s+'
    r'(?:rm|mv|restore|checkout|switch|reset|apply|am|stash(?!\s+(?:list|show))|revert|cherry-pick|merge|rebase|pull|clean|read-tree'
    r'|checkout-index|update-index)(?![\w-])')
_REDIRECTION = _rx(r'(?:>{1,2}\|?|(?<![\w-])--output(?:=|\s))[ \t]*(&\d|[^\s;&|<>()]*)')
_NO_FILE_TARGET = re.compile(r'^(&\d|/dev/null|\$null)$', re.IGNORECASE)
_TOOL_LINE = re.compile(r'"tool_(use|result)"', re.IGNORECASE)
_ASSISTANT_LINE = re.compile(r'"(type|role)":"assistant"', re.IGNORECASE)
_OTHER_TYPE_LINE = re.compile(r'^\{"type":"(?!assistant")', re.IGNORECASE)
_FENCE_ONLY = _rx(r'^\s*(`{3,}|~{3,})\s*$')
_SESSION_ID = re.compile(r'^[A-Za-z0-9-]+$')
_TYPE_LABEL = re.compile(r'^Type label:.*type:')
_TYPE_LINES = _rx(r'(?m)^\s*[*_`]*TYPE:.*$', re.IGNORECASE)
_VERDICT_OR_TYPE_LINES = _rx(r'(?m)^\s*[*_`]*(VERDICT|TYPE):.*$', re.IGNORECASE)
_NO_REVIEWER = 'The tgma:reviewer subagent did not run.'


def _fence_line(line, fence):
    """(True, the open fence after this line) for a line that opens or closes a code block,
    else (False, the fence as it was)."""
    match = _FENCE.search(line)
    if not match:
        return False, fence
    marker = match.group(1)
    if not fence:
        fence = marker
    elif marker.startswith(fence) and not ps_compat.trim(match.group(2)):
        fence = ''
    return True, fence


def _stored_path(folder, number):
    return os.path.join(runner_state.STATE_DIR, folder, 'issue-{}.json'.format(int(number)))


def _read_all_lines(path):
    """[IO.File]::ReadAllLines: the lines of a UTF-8 file, ended by \\r\\n, \\n or \\r."""
    lines = re.split(r'\r\n|\n|\r', ps_compat.read_all_text(path))
    if lines and lines[-1] == '':
        lines.pop()
    return lines


# ---------------------------------------------------------------- reviewer verdict

def get_review_verdict(message=''):
    """The last VERDICT: line of the implementer's final message, outside code blocks, with
    the rest of its section as the remarks. Returns None if there is no such line, or if its
    value is not exactly approve or changes-requested."""
    lines = _LINE_BREAK.split(message or '')
    fence = ''
    headings = []
    found = -1
    for index, line in enumerate(lines):
        is_fence, fence = _fence_line(line, fence)
        if is_fence or fence:
            continue
        if _HEADING.search(line):
            headings.append(index)
        elif _VERDICT_START.search(line):
            found = index
    if found < 0:
        return None
    match = _VERDICT_LINE.search(lines[found])
    if not match:
        return None
    verdict = match.group(1)

    # Without a heading above the verdict, only what follows it belongs to the review.
    start = found
    end = len(lines)
    for heading in headings:
        if heading < found:
            start = heading
        elif end == len(lines):
            end = heading
    remarks = [lines[index] for index in range(start + 1, end) if index != found]
    return {'verdict': verdict, 'remarks': ps_compat.trim('\n'.join(remarks))}


def get_type_mismatch(answer=''):
    """The reason of the last 'TYPE: mismatch' line of the reviewer's own answer, outside
    code blocks, or '' if there is none. If the answer gives its verdict only inside a code
    block, the lines of code blocks count too. An empty reason still blocks the auto merge."""
    answer = answer or ''
    with_blocks = not get_review_verdict(answer)
    fence = ''
    mismatch = ''
    for line in _LINE_BREAK.split(answer):
        is_fence, fence = _fence_line(line, fence)
        if is_fence:
            continue
        if fence and not with_blocks:
            continue
        match = _TYPE_MISMATCH.search(line)
        if match:
            reason = ps_compat.trim(match.group(1))
            # A negation ('none', 'n/a', 'does not apply'...) says there is no mismatch, but only
            # when it is the whole reason or ends a sentence: 'none of this is a fix' is real.
            if _NEGATION.search(reason):
                continue
            mismatch = reason or 'no reason given'
    # The reason goes into a PR comment and body: short, and it cannot notify anyone.
    mismatch = _SPACES.sub(' ', mismatch).replace('@', '(at)')
    if len(mismatch) > 200:
        mismatch = mismatch[:200].rstrip(ps_compat.DOTNET_WHITE_SPACE)
    return mismatch


def format_review_section(review=None):
    """The Reviewer section of a PR body, between two markers so that an iteration can
    replace it."""
    text = 'Reviewer: no verdict'
    if review:
        text = 'Reviewer: {}'.format(ps_compat.to_text(review.get('verdict')))
        mismatch = ps_compat.to_text(runner_native.get_opt(review, 'type_mismatch', ''))
        mismatch = ps_compat.trim(_SPACES.sub(' ', _REVIEWER_MARKER.sub('', mismatch)))
        if mismatch:
            text += '\n\nTYPE: mismatch - {}'.format(mismatch)
        remarks = ps_compat.trim(_REVIEWER_MARKER.sub('', ps_compat.to_text(review.get('remarks'))))
        if remarks:
            text += '\n\n{}'.format(remarks)
    return '<!-- tgma:reviewer -->\n## Reviewer\n\n{}\n<!-- /tgma:reviewer -->'.format(text)


def _set_section(body, section, number, name):
    """Replaces the last section between the markers of this name, or adds the section
    before the 'Closes #<n>' line of the body, or at its end."""
    body = body or ''
    old = None
    for old in re.finditer('(?s)<!-- tgma:{0} -->(?:(?!<!-- tgma:{0} -->).)*?<!-- /tgma:{0} -->'.format(name), body):
        pass
    if old:
        return body[:old.start()] + section + body[old.end():]
    if not section:
        return body
    closes = None
    for closes in re.finditer('(?m)^Closes #{}\\b'.format(int(number)), body):
        pass
    if closes:
        return body[:closes.start()] + section + '\n\n' + body[closes.start():]
    return ps_compat.trim('{}\n\n{}'.format(body, section))


def set_review_section(body='', section='', number=0):
    """Replaces the last Reviewer section of a PR body. A body without one gets it before its
    'Closes #<n>' line, or at the end."""
    return _set_section(body, section, number, 'reviewer')


def save_review_verdict(number=0, review=None, head='', held=False):
    """Stores the verdict for later steps, such as the present skill. 'head' is the commit
    the run ended on. A run without a verdict is stored too, so that an older verdict never
    remains. 'held' says that the open PR has commits which a failed review check held back."""
    folder = os.path.join(runner_state.STATE_DIR, 'reviews')
    os.makedirs(folder, exist_ok=True)
    doc = {'issue': int(number), 'verdict': None, 'fromReviewer': False, 'remarks': '', 'typeMismatch': None, 'typeLabelMissing': False,
           'crossReview': False, 'head': head or '', 'held': bool(held), 'updatedAt': runner_status.format_local_time()}
    if review:
        doc['verdict'] = review.get('verdict')
        doc['fromReviewer'] = ps_compat.is_true(runner_native.get_opt(review, 'from_reviewer', False))
        doc['remarks'] = review.get('remarks')
        mismatch = ps_compat.to_text(runner_native.get_opt(review, 'type_mismatch', ''))
        if mismatch:
            doc['typeMismatch'] = mismatch
        doc['typeLabelMissing'] = ps_compat.is_true(runner_native.get_opt(review, 'type_label_missing', False))
        # The backend that reviewed was below top: a carried approval still needs the Claude cross-review.
        doc['crossReview'] = ps_compat.is_true(runner_native.get_opt(review, 'cross_review', False))
    runner_status.write_atomic_file(_stored_path('reviews', number), kit.to_json(doc))


def read_stored_review(number=0):
    """The stored review file as text, or None if there is none. A file that cannot be read
    raises: taken for a missing one, it would be deleted by the restore below."""
    path = _stored_path('reviews', number)
    if os.path.exists(path):
        return ps_compat.read_all_text(path)
    return None


def restore_stored_review(number=0, text=None):
    """Puts the stored review back as it was before the agent ran: what a run writes there
    never counts, neither for that run nor for a later one."""
    if read_stored_review(number) == text:
        return
    runner_status.write_log('Issue #{}: the stored review changed during the run. Putting it back.'.format(number))
    path = _stored_path('reviews', number)
    if text is None:
        os.remove(path)
    else:
        runner_status.write_atomic_file(path, text)


def _read_stored(folder, number):
    """The stored document of an issue. Raises when the file is missing, empty or not JSON."""
    text = ps_compat.read_all_text(_stored_path(folder, number))
    if not text:
        raise ValueError('The file is empty.')
    return ps_compat.parse_json(text)


def test_held_commits(number=0):
    """The held flag of the stored review. False if there is no readable file."""
    try:
        return ps_compat.is_true(runner_native.get_opt(_read_stored('reviews', number), 'held', False))
    except (OSError, ValueError):
        return False


def test_verdicts_cover_head(number=0, head=''):
    """True if the stored reviewer verdict and the stored security verdict of the issue are
    both about commit 'head', or only the reviewer's with the security agent off. A missing or
    unreadable file covers nothing."""
    agent = sensitive_changes.test_security_agent(runner_state.PROJECT_DIR)
    for folder in ('reviews', 'security') if agent else ('reviews',):
        try:
            doc = _read_stored(folder, number)
        except (OSError, ValueError):
            return False
        if runner_native.get_opt(doc, 'head', '') != head:
            return False
    return True


def _patch_pr_body(pr, number, body):
    file = os.path.join(runner_state.STATE_DIR, 'pr-body-{}.md'.format(number))
    runner_status.write_utf8_file(file, body)
    # REST, not 'gh pr edit': gh 2.46 reads Projects (classic) there, which GitHub rejects.
    runner_native.invoke_gh(['api', '-X', 'PATCH', 'repos/{{owner}}/{{repo}}/pulls/{}'.format(pr), '-F', 'body=@{}'.format(file)])
    os.remove(file)


def update_pr_review(pr=0, number=0, section='', presentation_section='', tuned_section=None):
    """Puts the sections in the body of an open PR. A failure only warns: the stored files are
    right, and the run's PR comment holds the tuned constants. tuned_section: None leaves the
    body's one as it is, '' removes it."""
    try:
        view = runner_native.invoke_gh_json(['pr', 'view', str(pr), '--json', 'body'])
        body = set_review_section(ps_compat.to_text(runner_native.get_opt(view, 'body', '')), section, number)
        if presentation_section:
            body = set_presentation_section(body, presentation_section, number)
        if tuned_section is not None:
            body = _set_section(body, tuned_section, number, 'tuned')
        _patch_pr_body(pr, number, body)
    except Exception as error:
        runner_status.write_log('Warning: could not update the Reviewer section of PR #{}: {}'.format(pr, error))


def update_pr_cross_review_model(pr=0, number=0, model=''):
    """Names the model of the latest cross-review in the body of the PR. A failure only warns:
    the verdict is already posted."""
    section = '<!-- tgma:cross-review-model -->\nCross-review model: {}.\n<!-- /tgma:cross-review-model -->'.format(model)
    try:
        view = runner_native.invoke_gh_json(['pr', 'view', str(pr), '--json', 'body'])
        body = ps_compat.to_text(runner_native.get_opt(view, 'body', ''))
        _patch_pr_body(pr, number, _set_section(body, section, number, 'cross-review-model'))
    except Exception as error:
        runner_status.write_log('Warning: could not name the cross-review model in PR #{}: {}'.format(pr, error))


def update_pr_declaration(pr=0, number=0, message=''):
    """Puts the generator declaration of an iteration's final message in the body of the open
    PR. A failure only warns: the old declaration stays."""
    if not generated_assets.set_declaration_block('', message):
        return
    try:
        view = runner_native.invoke_gh_json(['pr', 'view', str(pr), '--json', 'body'])
        body = ps_compat.to_text(runner_native.get_opt(view, 'body', ''))
        _patch_pr_body(pr, number, generated_assets.set_declaration_block(body, message))
    except Exception as error:
        runner_status.write_log('Warning: could not update the generator declaration of PR #{}: {}'.format(pr, error))


# ---------------------------------------------------------------- presentation

def get_presentation(message=''):
    """The '## Presentation' section of the implementer's final message, outside code blocks:
    Summary (3 to 6 bullets), Gauges (Complexity, Dependencies, Benefit and Risk, 1 to 5, each
    with a reason) and Sensitive files ('- `path`: what it changes', or '- None'). Returns
    None if the section is missing or any part is malformed: it is never completed or
    guessed."""
    if not message:
        return None
    lines = _LINE_BREAK.split(message)
    fence = ''
    start = -1
    end = len(lines)
    for index, line in enumerate(lines):
        is_fence, fence = _fence_line(line, fence)
        if is_fence or fence:
            continue
        if start < 0:
            if _PRESENTATION_HEADING.search(line):
                start = index
        elif _HEADING.search(line):
            end = index
            break
    if start < 0:
        return None

    parts = {'summary': [], 'gauges': [], 'sensitive': []}
    part = ''
    for index in range(start + 1, end):
        line = ps_compat.trim(lines[index])
        if not line:
            continue
        match = _PART.search(line)
        if match:
            part = {'summary': 'summary', 'gauges': 'gauges', 'sensitive files': 'sensitive'}[match.group(1).lower()]
            continue
        match = _BULLET.search(line)
        if not part or not match:
            return None
        parts[part].append(ps_compat.trim(match.group(1)))

    if not 3 <= len(parts['summary']) <= 6:
        return None
    gauges = {}
    for entry in parts['gauges']:
        match = _GAUGE.search(entry)
        if not match:
            return None
        if any(ps_compat.equals_ignore_case(name, match.group(1)) for name in gauges):
            return None
        gauges[match.group(1)] = {'value': int(match.group(2)), 'reason': ps_compat.trim(match.group(3))}
    if len(gauges) != 4:
        return None
    sensitive = []
    if not parts['sensitive']:
        return None
    if not (len(parts['sensitive']) == 1 and _NONE.search(parts['sensitive'][0])):
        for entry in parts['sensitive']:
            match = _SENSITIVE.search(entry)
            if not match:
                return None
            sensitive.append({'path': ps_compat.trim(match.group(1)), 'change': ps_compat.trim(match.group(2))})
    return {'summary': list(parts['summary']), 'gauges': gauges, 'sensitive': sensitive}


def set_sensitive_files(presentation, head, base):
    """Replaces the sensitive files the implementer listed by those sensitive_changes.py finds
    on the commit 'head' against 'base', keeping its description of each (at most 50 files).
    When they cannot be told, one entry says so: it never reads as 'no sensitive file'."""
    try:
        files = sensitive_changes.get_sensitive_changes(head=head, base=base, project_dir=runner_state.PROJECT_DIR)['Files']
    except Exception as error:
        runner_status.write_log('Warning: could not list the sensitive files of {}: {}'.format(head, error))
        presentation['sensitive'] = [{'path': 'Not checked', 'change': 'run sensitive_changes.py.'}]
        return
    described = {item['path']: item['change'] for item in presentation['sensitive']}
    presentation['sensitive'] = [{'path': sensitive_changes.safe_file_name(path),
                                  'change': described.get(path, 'Not described by the implementer.')}
                                 for path in files[:50]]
    if len(files) > 50:
        presentation['sensitive'].append({'path': '... and {} more'.format(len(files) - 50),
                                          'change': 'run sensitive_changes.py.'})


def format_presentation_section(presentation=None):
    """The presentation as the PR body shows it, between markers so that an iteration can
    replace it."""
    text = 'No summary.'
    if presentation:
        rows = ['**Summary**']
        rows += ['- {}'.format(line) for line in presentation['summary']]
        rows += ['', '**Gauges** (1 to 5)']
        rows += ['- {}: {} - {}'.format(name, gauge['value'], gauge['reason']) for name, gauge in presentation['gauges'].items()]
        rows += ['', '**Sensitive files**']
        if not presentation['sensitive']:
            rows.append('- None')
        rows += ['- `{}`: {}'.format(item['path'], item['change']) for item in presentation['sensitive']]
        text = '\n'.join(rows)
    text = _PRESENTATION_MARKER.sub('', text)
    return '<!-- tgma:presentation -->\n## Presentation\n\n{}\n<!-- /tgma:presentation -->'.format(text)


def set_presentation_section(body='', section='', number=0):
    """Replaces the last Presentation section of a PR body, or adds one before its
    'Closes #<n>' line."""
    return _set_section(body, section, number, 'presentation')


def format_tuned_section(drifts=None):
    """The part of the PR body that gives the human both ways out of the constants tuned more
    than 20 % away from the ticket (runner_ticket_setup.get_tuned_constants). Empty without one."""
    if not drifts:
        return ''
    rows = '\n'.join(runner_ticket_setup.get_excerpt(row, 300).replace('<!--', '<! --') for row in drifts[:20])
    return ('<!-- tgma:tuned -->\n## Tuned constant: your call\n\n'
            "A constant was tuned more than 20 % away from the ticket's value (or its report line cannot be read), "
            'so this PR is kept out of the auto merge lane (`merge:present`):\n\n{}\n\n'
            'Two ways out:\n'
            '1. Keep the tuned constant: accept this PR.\n'
            "2. Keep the ticket's constant and change the target (it may itself be an untested approximation): "
            'choose Iterate and give the new target.\n'
            '<!-- /tgma:tuned -->').format(rows)


def save_presentation(number=0, presentation=None, head='', design_questions=''):
    """Stores the presentation of the head it describes. Missing is stored too (presentation
    null), so that an older presentation never stays for a newer head. The design questions
    are unchecked agent text that /tgma:present shows: cut, with every HTML comment opener
    broken (no tgma marker survives, even a nested one) and code fences removed."""
    folder = os.path.join(runner_state.STATE_DIR, 'presentations')
    os.makedirs(folder, exist_ok=True)
    file = _stored_path('presentations', number)
    head = head or ''
    # Questions of earlier runs stay until the PR merges: a run only adds its own entry, even
    # on the same head, and a run without questions adds and removes nothing.
    kept = []
    if os.path.exists(file):
        try:
            old = ps_compat.parse_json(ps_compat.read_all_text(file))
            kept = [{'head': ps_compat.to_text(ps_compat.get_member(entry, 'head')),
                     'text': ps_compat.to_text(ps_compat.get_member(entry, 'text'))}
                    for entry in ps_compat.as_list(ps_compat.get_member(old, 'designQuestions')) if ps_compat.is_true(entry)]
        except Exception:
            kept = []
    if design_questions:
        text = runner_ticket_setup.get_excerpt(design_questions, 3000).replace('<!--', '<! --').replace('`' * 3, "'''")
        if not any(entry['head'] == head and entry['text'] == text for entry in kept):
            kept.append({'head': head, 'text': text})
    doc = {'issue': int(number), 'head': head, 'missing': not presentation, 'summary': None, 'gauges': None, 'sensitive': None,
           'designQuestions': kept, 'updatedAt': runner_status.format_local_time()}
    if presentation:
        doc['summary'] = list(presentation['summary'])
        doc['gauges'] = presentation['gauges']
        doc['sensitive'] = list(presentation['sensitive'])
    runner_status.write_atomic_file(file, kit.to_json(doc))


# ---------------------------------------------------------------- reviewer check

def test_state_path(path=''):
    """True for a file of the runner's state folder, such as the diff written for the
    reviewer. The stored verdicts are not one: writing there is a change, so that none can
    be planted."""
    path = (path or '').replace('\\', '/')
    return bool(_STATE_FOLDER.search(path)) and not _PARENT_FOLDER.search(path) and not _REVIEWS_FOLDER.search(path)


def _unquote(match):
    inner = match.group(0)[1:-1]
    if _PLAIN_WORD.search(inner):
        return inner
    if test_state_path(inner):
        return '.tgma/state/Q'
    return 'Q'


def test_shell_change(command=''):
    """True if a shell command changes files of the worktree with git or writes one with a
    redirection. It does not know what other programs write."""
    # Heredocs, here-strings and quoted texts, such as commit messages, are not commands. A
    # quoted word or path is kept, without its quotes. A path of the state folder may hold
    # spaces: a short one stands for it.
    text = _HEREDOC.sub(r'<<\g<2>\g<3>', command or '')
    text = _HERE_STRING.sub('Q', text)
    text = _QUOTED.sub(_unquote, text)
    if _GIT_CHANGE.search(text):
        return True
    for match in _REDIRECTION.finditer(text):
        target = match.group(1)
        if not _NO_FILE_TARGET.search(target) and not test_state_path(target):
            return True
    return False


def get_agent_answer(data=None):
    """The text a subagent answered, from the toolUseResult of its call in a transcript. The
    message sent to the model wraps that text in lines of Claude Code, so it is not read. The
    first harnessNoteCount blocks and the last harnessTailCount ones are not the answer
    either."""
    blocks = ps_compat.as_list(runner_native.get_opt(data, 'content', []))
    first = ps_compat.to_int(runner_native.get_opt(data, 'harnessNoteCount', 0))
    end = len(blocks) - ps_compat.to_int(runner_native.get_opt(data, 'harnessTailCount', 0))
    texts = []
    for index in range(first, end):
        if ps_compat.same_text(runner_native.get_opt(blocks[index], 'type', ''), 'text'):
            texts.append(ps_compat.to_text(runner_native.get_opt(blocks[index], 'text', '')))
    return ps_compat.trim('\n'.join(texts))


def new_review_check(passed=False, reason='', verdict='', answer='', calls=0, changed_after=False, prompt=''):
    return {'passed': bool(passed), 'reason': reason, 'verdict': verdict, 'answer': answer, 'calls': calls,
            'changed_after': bool(changed_after), 'prompt': prompt}


def _equals_true(value):
    """value -eq $true of PowerShell for a parsed JSON value."""
    if isinstance(value, str):
        return value.lower() == 'true'
    return isinstance(value, (bool, int, float)) and value == 1


def _read_tool_calls(path):
    """The tool calls of the main agent in a transcript, in order, and the result of each by
    call id. None when a call cannot be read."""
    uses = []
    # As in the PowerShell tables, the case of an id does not count.
    seen = set()
    results = {}
    for line in _read_all_lines(path):
        if not _TOOL_LINE.search(line):
            continue
        try:
            entry = ps_compat.parse_json(line)
        except ValueError:
            # A lost call could be a change. A lost result only makes the check stricter.
            # A line cut short may only have its role. A line that starts with another type,
            # such as the copy of an API request, is not a call.
            if _ASSISTANT_LINE.search(line) and not _OTHER_TYPE_LINE.search(line):
                return None
            continue
        kind_of_entry = runner_native.get_opt(entry, 'type', '')
        from_assistant = ps_compat.same_text(kind_of_entry, 'assistant')
        from_user = ps_compat.same_text(kind_of_entry, 'user')
        if not (from_assistant or from_user) or ps_compat.is_true(runner_native.get_opt(entry, 'isSidechain', False)):
            continue
        for block in ps_compat.as_list(runner_native.get_opt(runner_native.get_opt(entry, 'message', None), 'content', [])):
            kind = runner_native.get_opt(block, 'type', '')
            if from_assistant and ps_compat.same_text(kind, 'tool_use'):
                key = ps_compat.to_text(runner_native.get_opt(block, 'id', '')).lower()
                if key not in seen:
                    seen.add(key)
                    uses.append(block)
            elif from_user and ps_compat.same_text(kind, 'tool_result'):
                # As for a call, the first line of a result counts.
                key = ps_compat.to_text(runner_native.get_opt(block, 'tool_use_id', '')).lower()
                if key in results:
                    continue
                denied = (ps_compat.is_true(runner_native.get_opt(entry, 'toolDenialKind', None))
                          or ps_compat.same_text(runner_native.get_opt(runner_native.get_opt(entry, 'permissionDecision', None), 'decision', ''), 'reject'))
                results[key] = {'is_error': ps_compat.is_true(runner_native.get_opt(block, 'is_error', False)), 'denied': denied,
                                'data': runner_native.get_opt(entry, 'toolUseResult', None)}
    return uses, results


def get_review_check(path='', number=0, work_dir='', merge_sha='', base_sha='', stored_review='', base=''):
    """Checks in the transcript of a run (one JSON document per line) that tgma:reviewer
    reviewed the final change. Passes if the last call of the reviewer answered 'VERDICT:
    approve' and nothing changed a file after it, or if the last call is at least the 2nd one
    and answered 'VERDICT: changes-requested': the implementer may then still fix remarks.
    Only the tool calls of the main agent and their results are read, never what a model says
    about them."""
    read = _read_tool_calls(path)
    if read is None:
        return new_review_check(False, 'A tool call in the transcript of the run cannot be read.')
    uses, results = read

    # The calls of the reviewer, and the last change of a file after the latest one.
    calls = 0
    last = None
    prompt = ''
    change = ''
    # A shell command that names the stored verdicts may write one (cp, tee, sed...). It only
    # matters without a call: after a review, the runner overwrites the stored file.
    names_reviews = False
    names_pattern = re.compile('\\.tgma[\\\\/.]+state[\\\\/.]+reviews|\\bissue-{}\\.json\\b'.format(int(number)), re.IGNORECASE)
    for use in uses:
        name = ps_compat.to_text(runner_native.get_opt(use, 'name', ''))
        params = runner_native.get_opt(use, 'input', None)
        result = results.get(ps_compat.to_text(runner_native.get_opt(use, 'id', '')).lower())
        failed = bool(result and result['is_error'])
        agent = ''
        if ps_compat.same_text(name, 'Agent') or ps_compat.same_text(name, 'Task'):
            agent = ps_compat.to_text(runner_native.get_opt(params, 'subagent_type', 'general-purpose'))
        if agent == 'tgma:reviewer':
            calls += 1
            last = result
            prompt = ps_compat.to_text(runner_native.get_opt(params, 'prompt', ''))
            change = ''
        elif result and result['denied']:
            continue
        elif ps_compat.has_text(('Edit', 'MultiEdit', 'Write', 'NotebookEdit'), name):
            file = ps_compat.to_text(runner_native.get_opt(params, 'file_path', runner_native.get_opt(params, 'notebook_path', '')))
            if not failed and not test_state_path(file):
                change = '{} of {}'.format(name, file)
        elif ps_compat.same_text(name, 'Bash') or ps_compat.same_text(name, 'PowerShell'):
            # A command that failed may have changed files before it did.
            command = ps_compat.to_text(runner_native.get_opt(params, 'command', ''))
            if test_shell_change(command):
                change = 'the {} command {}'.format(name, _LINE_BREAK.split(command)[0])
            # The file name too, for a command run from inside the state folder.
            if names_pattern.search(command):
                names_reviews = True
        elif agent and not failed:
            change = 'a run of the {} subagent'.format(agent)
        elif ps_compat.same_text(name, 'SendMessage') and not failed:
            # It makes a subagent work again.
            change = 'a message sent to a subagent'

    if calls == 0:
        # A run that changed no file keeps the approval stored for the issue instead of asking
        # for a review of nothing. Only the approval of a real call, read before the agent ran,
        # counts. Git decides, not only the transcript: the stored head must be HEAD, or HEAD
        # must be the runner's own merge on top of it, or hold nothing else than clean base merges.
        if number > 0 and work_dir and not change and not names_reviews:
            stored = None
            try:
                stored = ps_compat.parse_json(stored_review)
            except ValueError:
                pass
            if (stored and runner_native.get_opt(stored, 'verdict', '') == 'approve'
                    and _equals_true(runner_native.get_opt(stored, 'fromReviewer', False))
                    and test_review_covers_head(ps_compat.to_text(runner_native.get_opt(stored, 'head', '')), work_dir, merge_sha, base_sha, base)):
                check = new_review_check(True, '', 'approve')
                # The stored review as a whole: its type check still blocks the auto merge.
                check['carried'] = {
                    'verdict': 'approve', 'from_reviewer': True, 'remarks': ps_compat.to_text(runner_native.get_opt(stored, 'remarks', '')),
                    'type_mismatch': ps_compat.to_text(runner_native.get_opt(stored, 'typeMismatch', '')),
                    'type_label_missing': ps_compat.is_true(runner_native.get_opt(stored, 'typeLabelMissing', False)),
                    'cross_review': ps_compat.is_true(runner_native.get_opt(stored, 'crossReview', False))}
                return check
        return new_review_check(False, _NO_REVIEWER)
    answer = ''
    if last and not last['is_error']:
        status = ps_compat.to_text(runner_native.get_opt(last['data'], 'status', 'completed'))
        if not ps_compat.same_text(status, 'completed'):
            return new_review_check(
                False, "The last call of tgma:reviewer has no answer in its result (status '{}'): it must run in the foreground.".format(status),
                calls=calls)
        answer = get_agent_answer(last['data'])
    # The reviewer may put its verdict in a code block: the closing fence is not its last word.
    last_line = ''
    for line in _LINE_BREAK.split(answer):
        if ps_compat.trim(line) and not _FENCE_ONLY.search(line):
            last_line = line
    verdict = ps_compat.to_text(runner_native.get_opt(get_review_verdict(last_line), 'verdict', ''))
    reason = ''
    if not verdict:
        reason = 'The last call of tgma:reviewer did not end with a verdict.'
    elif verdict == 'changes-requested':
        if calls < 2:
            reason = 'tgma:reviewer ran once and requested changes: the second round did not run.'
    elif change:
        reason = 'Files changed after the last call of tgma:reviewer, so its approval does not cover them. Last change: {}'.format(change)
    changed_after = verdict == 'approve' and bool(change)
    return new_review_check(not reason, reason, verdict, answer, calls, changed_after, prompt)


def find_transcript(session_id=''):
    """The transcript of a session: <Claude folder>/projects/<key>/<session id>.jsonl. The id
    is unique, so the key, which Claude Code derives from the worktree path, is not rebuilt."""
    if not _SESSION_ID.search(session_id or ''):
        return None
    folder = memory_dirs.get_claude_home()
    if not folder:
        raise kit.KitError('The home folder of the user is not known.')
    projects = os.path.join(folder, 'projects')
    try:
        names = sorted(os.listdir(projects))
    except OSError:
        return None
    for name in names:
        # Get-ChildItem lists no hidden folder.
        if os.name != 'nt' and name.startswith('.'):
            continue
        path = os.path.join(projects, name, '{}.jsonl'.format(session_id))
        if os.path.isdir(os.path.join(projects, name)) and os.path.isfile(path):
            return path
    return None


def test_review_never_called(check=None):
    """True when a check failed only because tgma:reviewer was never called (0 calls in a
    readable transcript)."""
    return bool(check) and not check['passed'] and check['calls'] == 0 and check['reason'] == _NO_REVIEWER


def test_second_round_missing(check=None):
    """True when a check failed only because the second review round did not run, the review
    never ran, or files changed after an approval: each gets one follow-up in the same
    session."""
    return ((bool(check) and not check['passed'] and check['calls'] == 1 and check['verdict'] == 'changes-requested')
            or test_review_never_called(check)
            or (bool(check) and not check['passed'] and ps_compat.is_true(runner_native.get_opt(check, 'changed_after', False))))


def test_review_covers_head(stored_head='', work_dir='', merge_sha='', base_sha='', base=''):
    """True when the worktree is clean and its HEAD is the head the stored review covered, or
    is merge_sha, the merge the runner made before starting the agent, of base_sha into that
    head, or only merged origin/<base> cleanly into it since."""
    if not stored_head:
        return False
    if ps_compat.trim(runner_native.invoke_git(['status', '--porcelain'], work_dir=work_dir, allow_fail=True).out):
        return False
    out = ps_compat.trim(runner_native.invoke_git(['rev-list', '--parents', '-n', '1', 'HEAD'], work_dir=work_dir, allow_fail=True).out)
    parts = _SPACES.split(out)
    if parts[0] == stored_head:
        return True
    if len(parts) == 3 and parts[0] == merge_sha and parts[1] == stored_head and parts[2] == base_sha:
        return True
    return bool(base) and security_review.test_base_merge_only(stored_head, parts[0], base)


def get_run_review_check(session_id='', number=0, work_dir='', merge_sha='', base_sha='', stored_review='', base=''):
    """The review check of a run. A transcript that is missing or unreadable fails it."""
    try:
        path = find_transcript(session_id)
        if path:
            return get_review_check(path, number, work_dir, merge_sha, base_sha, stored_review, base)
        return new_review_check(False, "No transcript was found for the session '{}'.".format(session_id))
    except Exception as error:
        return new_review_check(False, 'The transcript of the run cannot be read: {}'.format(error))


def get_reviewer_remarks(answer=''):
    """The remarks of the reviewer's own answer: all of it but its VERDICT: and TYPE: lines."""
    return ps_compat.trim(_VERDICT_OR_TYPE_LINES.sub('', answer))


def get_checked_review(check=None, report='', ticket_file=''):
    """The review a PR shows: None if the check failed, else the verdict of the transcript.
    The remarks are those of the implementer's report, or the reviewer's own answer if the
    report does not give that verdict."""
    if not check['passed']:
        return None
    carried = runner_native.get_opt(check, 'carried', None)
    if carried:
        return carried
    # agy's stand-in check has no call: its verdict is never carried over, and there is no
    # reviewer prompt to check.
    from_reviewer = ps_compat.to_int(runner_native.get_opt(check, 'calls', 0)) > 0
    # The type check only runs if the reviewer's prompt holds the ticket's 'Type label:' line.
    label_missing = False
    if from_reviewer and ticket_file and os.path.exists(ticket_file):
        label_lines = [line for line in _read_all_lines(ticket_file) if _TYPE_LABEL.search(line)]
        label_missing = bool(label_lines) and ps_compat.trim(label_lines[0]) not in ps_compat.to_text(runner_native.get_opt(check, 'prompt', ''))
    review = get_review_verdict(report)
    # Only the reviewer's own answer gives the type mismatch, never the implementer's report.
    answer = ps_compat.to_text(check['answer'])
    mismatch = get_type_mismatch(answer)
    if review and review['verdict'] == check['verdict']:
        # A copied TYPE: line would reach the PR body as written, '@' included.
        review['remarks'] = ps_compat.trim(_TYPE_LINES.sub('', review['remarks']))
        review['type_mismatch'] = mismatch
        review['type_label_missing'] = label_missing
        review['from_reviewer'] = from_reviewer
        return review
    runner_status.write_log("Warning: the report of the implementer does not give the reviewer's verdict, '{}'. The transcript counts.".format(
        check['verdict']))
    remarks = get_reviewer_remarks(answer)
    return {'verdict': check['verdict'], 'remarks': remarks, 'type_mismatch': mismatch, 'type_label_missing': label_missing,
            'from_reviewer': from_reviewer}
