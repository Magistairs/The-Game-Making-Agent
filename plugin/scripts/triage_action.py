"""The label and comment actions of the triage decisions, shared by the triage skill and
the dashboard's Triage tab, so that the rules live in one place. Prints one JSON object
{ ok, message }.

    python3 triage_action.py --project-dir <dir> --number <n> --action <action>
        [--text <text>] [--value <value>]

--project-dir: the project's main checkout (gh runs there).
--number: the issue number.
--action: accept (status:accepted, optional --value priority), discuss (status:discuss and
    --text as the question, in a comment), later (status:icebox), refuse (closes as not
    planned with --text as the reason), priority (--value high|normal|low) or lane
    (--value auto|present: adds the merge:* label and removes the other one).
--text: the question of discuss, or the reason of refuse.
--value: the priority or the lane.
"""
import argparse
import json
import os
import re
import sys
import tempfile

import gh_lib
import kit

ACTIONS = ('accept', 'discuss', 'later', 'refuse', 'priority', 'lane')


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


def add_triage_comment(body, number, project_dir):
    handle, file = tempfile.mkstemp()
    os.close(handle)
    try:
        with open(file, 'w', encoding='utf-8', newline='') as stream:
            stream.write(body)
        gh_lib.gh_text(['issue', 'comment', number, '--body-file', file], cwd=project_dir)
    finally:
        try:
            os.remove(file)
        except OSError:
            pass


def invoke_triage_action(project_dir, number, action, text='', value=''):
    number = str(number)
    if not re.search(r'\A[1-9][0-9]{0,8}\Z', number):
        return {'ok': False, 'message': "Invalid issue number '{}'.".format(number)}
    text = text.strip()
    view = json.loads(gh_lib.gh_text(['issue', 'view', number, '--json', 'labels,state'], cwd=project_dir))
    labels = [str(label.get('name') or '') for label in view.get('labels') or []]
    action = action.lower()
    if action == 'accept':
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


def main(argv=None):
    kit.utf8_stdio()
    parser = argparse.ArgumentParser(description='The label and comment actions of the triage decisions.')
    parser.add_argument('--project-dir', required=True)
    parser.add_argument('--number', required=True)
    parser.add_argument('--action', required=True, type=str.lower, choices=ACTIONS)
    parser.add_argument('--text', default='')
    parser.add_argument('--value', default='')
    options = parser.parse_args(argv)
    try:
        outcome = invoke_triage_action(options.project_dir, options.number, options.action, options.text, options.value)
    except Exception as error:
        outcome = {'ok': False, 'message': str(error)}
    if outcome['ok']:
        gh_lib.set_your_turn_stale(options.project_dir)
    print(kit.to_json(outcome, None))
    return 0


if __name__ == '__main__':
    sys.exit(main())
