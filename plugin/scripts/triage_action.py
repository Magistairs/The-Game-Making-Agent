"""The label and comment actions of the triage decisions, used by the triage skill, so that the
rules live in one place. Prints one JSON object { ok, message }.

    python3 triage_action.py --project-dir <dir> --number <n> --action <action>
        [--text <text>] [--value <value>]
    python3 triage_action.py --project-dir <dir> --batch-file <json>

--project-dir: the project's main checkout (gh runs there).
--number: the issue number.
--action: accept (status:accepted, optional --value priority), discuss (status:discuss and
    --text as the question, in a comment), later (status:icebox), refuse (closes as not
    planned with --text as the reason), priority (--value high|normal|low), lane
    (--value auto|present: adds the merge:* label and removes the other one) or forward (a
    "Kit proposal:" issue only, which accept refuses: files it on the kit repository and
    closes it with the link).
--text: the question of discuss, or the reason of refuse.
--value: the priority or the lane.
--batch-file: several actions in one call, instead of the options above: a JSON array of
    { "number": 7, "action": "refuse", "text": "...", "value": "..." } (text and value
    optional). Prints a JSON array with one { number, ok, message } per item, in order; an item
    that fails does not stop the next ones.
"""
import argparse
import json
import os
import re
import sys
import tempfile

import gh_lib
import improver
import kit
import trust

ACTIONS = ('accept', 'discuss', 'later', 'refuse', 'priority', 'lane', 'forward')
# The title prefix and the first line that improver.publish_kit_issues gives a proposal.
_KIT_TITLE = re.compile(r'\A\s*Kit proposal:\s*', re.IGNORECASE)
_KIT_HEADER = re.compile(r'\A\s*Proposed by the tgma improver for the kit repository [^\n]*\n?\s*')
_KIT_LABELS = ('type:workflow', 'status:proposed')


def set_group_label(group, new, labels, number, project_dir):
    """One edit: the new label of a group (status, priority or merge) replaces the ones the
    issue has, in the same command."""
    edit = ['issue', 'edit', number]
    for old in [label for label in labels if label.lower().startswith(group.lower() + ':') and label.lower() != new.lower()]:
        edit += ['--remove-label', old]
    if new.lower() not in [label.lower() for label in labels]:
        edit += ['--add-label', new]
    if len(edit) > 3:
        gh_lib.gh_text(edit, cwd=project_dir)


def gh_with_body(arguments, body, project_dir):
    """Runs gh with the body in a --body-file. Returns its output."""
    handle, file = tempfile.mkstemp()
    os.close(handle)
    try:
        with open(file, 'w', encoding='utf-8', newline='') as stream:
            stream.write(body)
        return gh_lib.gh_text(arguments + ['--body-file', file], cwd=project_dir)
    finally:
        try:
            os.remove(file)
        except OSError:
            pass


def add_triage_comment(body, number, project_dir):
    gh_with_body(['issue', 'comment', number], body, project_dir)


def forward_to_kit(number, project_dir):
    """Files a kit proposal on the kit repository, which may be public, and closes it here."""
    issue = gh_lib.gh_json(['api', 'repos/{{owner}}/{{repo}}/issues/{}'.format(number)], cwd=project_dir)
    title = str(issue.get('title') or '')
    if not _KIT_TITLE.match(title):
        return {'ok': False, 'message': '#{} is not a kit proposal.'.format(number)}
    if str(issue.get('state') or '').lower() != 'open':
        return {'ok': False, 'message': '#{} is not open.'.format(number)}
    if not trust.test_trusted_association(issue):
        return {'ok': False, 'message': '#{} has an untrusted author: it is not forwarded.'.format(number)}
    repository = kit.kit_issue_repository(project_dir)
    if not repository:
        return {'ok': False, 'message': 'No kit repository is configured.'}
    title = _KIT_TITLE.sub('', title)
    body = _KIT_HEADER.sub('', str(issue.get('body') or ''))
    # The improver scanned the proposal when it filed it: it may have been edited since.
    secret = improver.find_improver_secret(title + '\n' + body)
    if secret:
        return {'ok': False, 'message': '#{} looks like it holds a secret ({}): it is not forwarded.'.format(number, secret)}
    # gh refuses to create an issue with a label that the repository lacks.
    existing = [str(label.get('name') or '').lower() for label in gh_lib.gh_json(
        ['label', 'list', '--repo', repository, '--limit', kit.GH_LIST_LIMIT, '--json', 'name'], cwd=project_dir) or []]
    labels = [label for label in _KIT_LABELS if label in existing]
    missing = [label for label in _KIT_LABELS if label not in existing]
    url = gh_with_body(['issue', 'create', '--repo', repository, '--title', title]
                       + (['--label', ','.join(labels)] if labels else []), body, project_dir)
    warning = ' Warning: filed without {}, which the kit repository lacks.'.format(', '.join(missing)) if missing else ''
    try:
        gh_lib.gh_text(['issue', 'close', number, '--reason', 'completed', '--comment', 'Forwarded to the kit: ' + url],
                       cwd=project_dir)
    except kit.CommandError as error:
        # A second forward would file the kit issue twice.
        return {'ok': False, 'message': 'Filed {}, but #{} stays open, close it by hand: {}{}'.format(url, number, error, warning)}
    return {'ok': True, 'message': '#{} forwarded to the kit: {}{}'.format(number, url, warning)}


def invoke_triage_action(project_dir, number, action, text='', value=''):
    number = str(number)
    if not re.search(r'\A[1-9][0-9]{0,8}\Z', number):
        return {'ok': False, 'message': "Invalid issue number '{}'.".format(number)}
    text = text.strip()
    view = json.loads(gh_lib.gh_text(['issue', 'view', number, '--json', 'labels,state,title'], cwd=project_dir))
    labels = [str(label.get('name') or '') for label in view.get('labels') or []]
    action = action.lower()
    if action == 'forward':
        return forward_to_kit(number, project_dir)
    if action == 'accept':
        if _KIT_TITLE.match(str(view.get('title') or '')):
            return {'ok': False, 'message': 'A kit proposal is never accepted here: forward it to the kit '
                                            '(/tgma:triage, --action forward).'}
        if 'type:prototype' in [label.lower() for label in labels]:
            return {'ok': False, 'message': 'A prototype epic starts its branch in the triage skill: accept it there.'}
        if value and value not in ('high', 'normal', 'low'):
            return {'ok': False, 'message': "Invalid priority '{}': expected high, normal or low.".format(value)}
        set_group_label('status', 'status:accepted', labels, number, project_dir)
        if value:
            set_group_label('priority', 'priority:' + value, labels, number, project_dir)
        return {'ok': True, 'message': '#{} accepted: it will be split by triage.'.format(number)}
    if action == 'discuss':
        if not text:
            return {'ok': False, 'message': 'Write the question first.'}
        add_triage_comment(text, number, project_dir)
        set_group_label('status', 'status:discuss', labels, number, project_dir)
        return {'ok': True, 'message': '#{} kept for discussion, question posted.'.format(number)}
    if action == 'later':
        set_group_label('status', 'status:icebox', labels, number, project_dir)
        return {'ok': True, 'message': '#{} kept for later.'.format(number)}
    if action == 'refuse':
        if not text:
            return {'ok': False, 'message': 'Write the reason first.'}
        # The reason goes through a file, as the question does.
        add_triage_comment('Refused at triage: ' + text, number, project_dir)
        gh_lib.gh_text(['issue', 'close', number, '--reason', 'not planned'], cwd=project_dir)
        return {'ok': True, 'message': '#{} refused.'.format(number)}
    if action == 'priority':
        if value not in ('high', 'normal', 'low'):
            return {'ok': False, 'message': "Invalid priority '{}': expected high, normal or low.".format(value)}
        set_group_label('priority', 'priority:' + value, labels, number, project_dir)
        return {'ok': True, 'message': '#{} priority set to {}.'.format(number, value)}
    if action == 'lane':
        if value not in ('auto', 'present'):
            return {'ok': False, 'message': "Invalid lane '{}': expected auto or present.".format(value)}
        set_group_label('merge', 'merge:' + value, labels, number, project_dir)
        return {'ok': True, 'message': '#{} merge lane set to {}.'.format(number, value)}
    return None


def run_action(project_dir, number, action, text='', value=''):
    """The answer of one action, a failure included. A success marks the Your turn counts stale."""
    try:
        outcome = invoke_triage_action(project_dir, number, action, text, value)
    except Exception as error:
        outcome = {'ok': False, 'message': str(error)}
    if outcome['ok']:
        gh_lib.set_your_turn_stale(project_dir)
    return outcome


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The label and comment actions of the triage decisions.')
    parser.add_argument('--project-dir', required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--number')
    target.add_argument('--batch-file')
    parser.add_argument('--action', type=str.lower, choices=ACTIONS)
    parser.add_argument('--text', default='')
    parser.add_argument('--value', default='')
    options = parser.parse_args(argv)
    if options.batch_file is not None:
        if options.action or options.text or options.value:
            parser.error('--batch-file takes the action, text and value of each item from the file')
        outcome = kit.run_batch(options.batch_file, 'number', ACTIONS, {'text': str, 'value': str},
                                lambda item: run_action(options.project_dir, **item))
    elif not options.action:
        parser.error('--number needs --action')
    else:
        outcome = run_action(options.project_dir, options.number, options.action, options.text, options.value)
    print(kit.to_json(outcome, None))
    return 0


if __name__ == '__main__':
    sys.exit(main())
