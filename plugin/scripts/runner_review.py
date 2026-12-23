"""The verdict and type lines of a review report (the cross-review and the final review), the
stored type check of an issue, the sections the runner keeps in a PR body, the presentation
of a PR, and the transcript of a session.

A review is a dict: verdict ('approve' or 'changes-requested') and remarks. A presentation is
a dict: summary (texts), gauges (name -> {value, reason}), sensitive ({path, change} items).
The stored type check, .tgma/state/reviews/issue-<n>.json, is written by
cross_review.save_cross_review_type.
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
import runner_test_check
import runner_ticket_setup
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
_PRESENTATION_MARKER = _rx(r'<!--\s*/?tgma:presentation\s*-->', re.IGNORECASE)
_PRESENTATION_HEADING = _rx(r'^ {0,3}#{1,2}\s+Presentation\s*$', re.IGNORECASE)
_PART = re.compile(r'^[*_]*(Summary|Gauges|Sensitive files)[*_]*:[*_]*$', re.IGNORECASE)
_BULLET = _rx(r'^[-*]\s+(\S.*)$')
_GAUGE = _rx('^(Complexity|Dependencies|Benefit|Risk):\\s*([1-5])\\s*[-:\u2013\u2014]\\s*(\\S.*)$', re.IGNORECASE)
_NONE = re.compile(r'^`?None`?\.?$', re.IGNORECASE)
_SENSITIVE = _rx(r'^`?([^`:]+?)`?:\s*(\S.*)$')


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


# ---------------------------------------------------------------- review report

def get_review_verdict(message=''):
    """The last VERDICT: line of a review report, outside code blocks, with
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


def read_stored_review(number=0):
    """The stored type check file as text, or None if there is none. A file that cannot be read
    raises: taken for a missing one, it would be deleted by the restore below."""
    path = _stored_path('reviews', number)
    if os.path.exists(path):
        return ps_compat.read_all_text(path)
    return None


def restore_stored_review(number=0, text=None):
    """Puts the stored type check back as it was before the agent ran: what a run writes there
    never counts, neither for that run nor for a later one."""
    if read_stored_review(number) == text:
        return
    runner_status.write_log('Issue #{}: the stored type check changed during the run. Putting it back.'.format(number))
    path = _stored_path('reviews', number)
    if text is None:
        os.remove(path)
    else:
        runner_status.write_atomic_file(path, text)


def test_delivered_head(number=0, head=''):
    """True if the runner delivered commit 'head' of the issue's PR: the stored presentation is
    about it and is marked delivered (mark_delivered). A run that pushed 'head' and stopped
    before its delivery (quota, sign-in, turn limit, block, failure) stored the presentation
    without the mark. A file written before the mark existed has no 'delivered' key and counts
    as delivered. A missing or unreadable file covers nothing."""
    doc = kit.read_json(_stored_path('presentations', number), None)
    return (bool(head) and runner_native.get_opt(doc, 'head', '') == head
            and ps_compat.is_true(runner_native.get_opt(doc, 'delivered', True)))


def mark_delivered(number=0, head=''):
    """Marks the stored presentation of commit 'head' as delivered: the run that stored it
    opened the PR or posted its iteration on the open one, or put the issue in review. Nothing
    is written when the stored presentation is about another head, or is missing."""
    file = _stored_path('presentations', number)
    doc = kit.read_json(file, None)
    if not head or runner_native.get_opt(doc, 'head', '') != head:
        return
    runner_status.write_atomic_file(file, kit.to_json(dict(doc, delivered=True)))


def test_type_check_covers(number=0, head='', base='', work_dir=None):
    """True if the stored type check of the issue is still about commit 'head': the head it
    judged, or one that only adds clean merges of origin/<base> on top of it. The final review
    keeps its verdict over such merges without running again, so nothing would write the type
    check again. Also true when git cannot tell: a kept mismatch only brings the PR to the
    human. False without a stored file or a judged head."""
    judged = ps_compat.to_text(runner_native.get_opt(kit.read_json(_stored_path('reviews', number), None), 'head', ''))
    if not judged or not head:
        return False
    try:
        return runner_native.test_only_clean_merges(judged, base, head, work_dir)
    except Exception as error:
        runner_status.write_log('Issue #{}: cannot compare the stored type check with {} ({}). It stays.'.format(
            number, head[:7], error))
        return True


def clear_type_check(number=0):
    """After the implementer delivered commits: the stored type check was about the change
    before them, and the final review checks the new one."""
    try:
        os.remove(_stored_path('reviews', number))
    except FileNotFoundError:
        pass


def _read_stored(folder, number):
    """The stored document of an issue. Raises when the file is missing, empty or not JSON."""
    text = ps_compat.read_all_text(_stored_path(folder, number))
    if not text:
        raise ValueError('The file is empty.')
    return ps_compat.parse_json(text)


def mark_reviewer_send_back(number=0, sent=True):
    """The issue goes back to the implementer for a changes-requested cross-review, whose type
    check is already stored. The mark goes with that file when the implementer delivers commits
    (clear_type_check), with the next review that stores one, and with sent=False, once the
    human was told that the run changed nothing. A failure only warns: the send-back or the
    block matters more."""
    try:
        doc = dict(_read_stored('reviews', number), reviewerSendBack=sent)
        runner_status.write_atomic_file(_stored_path('reviews', number), kit.to_json(doc))
    except (OSError, ValueError) as error:
        runner_status.write_log('Warning: could not mark the reviewer send-back of #{}: {}'.format(number, error))


def test_reviewer_send_back(number=0):
    """True if a reviewer sent the issue back and nothing dropped the mark since
    (mark_reviewer_send_back). False without a readable file."""
    try:
        return ps_compat.is_true(runner_native.get_opt(_read_stored('reviews', number), 'reviewerSendBack', False))
    except (OSError, ValueError):
        return False


def _patch_pr_body(pr, number, body):
    file = os.path.join(runner_state.STATE_DIR, 'pr-body-{}.md'.format(number))
    runner_status.write_utf8_file(file, body)
    # REST, not 'gh pr edit': gh 2.46 reads Projects (classic) there, which GitHub rejects.
    runner_native.invoke_gh(['api', '-X', 'PATCH', 'repos/{{owner}}/{{repo}}/pulls/{}'.format(pr), '-F', 'body=@{}'.format(file)])
    os.remove(file)


def update_pr_sections(pr=0, number=0, presentation_section='', tuned_section=None):
    """Puts the sections in the body of an open PR. A failure only warns: the stored files are
    right, and the run's PR comment holds the tuned constants. tuned_section: None leaves the
    body's one as it is, '' removes it. The Reviewer section of a PR opened when the
    implementer still called a reviewer is removed: its verdict was about an older head."""
    try:
        view = runner_native.invoke_gh_json(['pr', 'view', str(pr), '--json', 'body'])
        body = _set_section(ps_compat.to_text(runner_native.get_opt(view, 'body', '')), '', number, 'reviewer')
        if presentation_section:
            body = set_presentation_section(body, presentation_section, number)
        if tuned_section is not None:
            body = _set_section(body, tuned_section, number, 'tuned')
        _patch_pr_body(pr, number, body)
    except Exception as error:
        runner_status.write_log('Warning: could not update the description of PR #{}: {}'.format(pr, error))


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


def get_declared_body(pr='', message=''):
    """The description of the open PR (pr is '' before it exists) with the generator declaration
    of the run's final message, before update_pr_declaration writes it there."""
    return generated_assets.set_declaration_block(runner_test_check.read_pr_body(pr) if pr else '', message)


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
    null), so that an older presentation never stays for a newer head. The head is stored as
    not delivered: mark_delivered changes that once the run has delivered it. The design questions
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
    doc = {'issue': int(number), 'head': head, 'delivered': False, 'missing': not presentation, 'summary': None,
           'gauges': None, 'sensitive': None, 'designQuestions': kept, 'updatedAt': runner_status.format_local_time()}
    if presentation:
        doc['summary'] = list(presentation['summary'])
        doc['gauges'] = presentation['gauges']
        doc['sensitive'] = list(presentation['sensitive'])
    runner_status.write_atomic_file(file, kit.to_json(doc))


# ---------------------------------------------------------------- transcript

find_transcript = memory_dirs.find_transcript
