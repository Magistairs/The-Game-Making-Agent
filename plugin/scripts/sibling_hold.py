"""Holds the ready tickets of a group (same milestone, same type) after two implementer blocks
in a row on the same environment cause: each of them would block the same way.

The milestone of a ticket is the epic of its 'Part of #<n>' line. Tickets without one form a
group per type.

.tgma/state/sibling-holds.json holds one entry per group, shared by the ticket lanes:
{'<milestone>|<type>': {'cause', 'tickets'[, 'signature', 'notified']}}. 'cause' is the last
block's, 'tickets' the numbers it blocked. An entry with a 'signature' (get_signature when the
hold began) is a hold.
"""
import contextlib
import hashlib
import os
import time

import kit
import ps_compat
import runner_native
import runner_notifications
import runner_queue
import runner_state
import runner_status
import triage_rule

# The causes of the environment: a missing input or any other cause is the ticket's own.
HOLD_CAUSES = ('refused-command', 'missing-tool')


def _path():
    return os.path.join(runner_state.STATE_DIR, 'sibling-holds.json')


def _read():
    entries = kit.read_json(_path(), {})
    return entries if isinstance(entries, dict) else {}


def _save(entries):
    try:
        kit.write_json_atomic(_path(), entries)
    except OSError as error:
        runner_status.write_log('Warning: could not write sibling-holds.json: {}'.format(error))


@contextlib.contextmanager
def _locked():
    """One lane at a time changes the file. A lock still taken after 2 seconds is ignored: the
    write is atomic, so at worst one block is not counted."""
    lock = None
    for _attempt in range(40):
        try:
            lock = runner_status._open_lock(_path() + '.lock')
            break
        except OSError:
            time.sleep(0.05)
    try:
        yield
    finally:
        if lock is not None:
            os.close(lock)


def _group(issue):
    """The key of the group of an issue, from its labels and its body."""
    types = sorted(name.lower() for name in ps_compat.label_names(issue) if name.lower().startswith('type:'))
    parent = triage_rule.get_parent_number(ps_compat.to_text(runner_native.get_opt(issue, 'body')))
    return '{}|{}'.format(parent or '', ','.join(types))


def _number(issue):
    return ps_compat.to_int(runner_native.get_opt(issue, 'number'))


def _numbers(numbers):
    return ', '.join('#{}'.format(number) for number in numbers)


def get_signature():
    """One hash of the kit's files and of the project's configuration."""
    paths = [kit.config_path(runner_state.PROJECT_DIR), os.path.join(runner_state.PROJECT_DIR, '.claude', 'settings.json')]
    for folder, folders, names in os.walk(kit.PLUGIN_ROOT):
        folders[:] = sorted(name for name in folders if name != '__pycache__')
        paths += [os.path.join(folder, name) for name in sorted(names)]
    digest = hashlib.sha256()
    for path in paths:
        try:
            with open(path, 'rb') as stream:
                content = stream.read()
        except OSError:
            content = b''
        digest.update('{} {}\n'.format(os.path.basename(path), hashlib.sha256(content).hexdigest()).encode('utf-8'))
    return digest.hexdigest()


def register_block(issue, cause):
    """An implementer run of 'issue' ended blocked on 'cause' (block_triage.get_block_cause). The
    second block in a row of its group on the same environment cause starts a hold."""
    group, number = _group(issue), _number(issue)
    text = '{} {}'.format(cause['kind'], cause['what']) if cause else ''
    with _locked():
        entries = _read()
        entry = entries.get(group)
        same = bool(entry) and ps_compat.same_text(entry['cause'], text)
        if entry and 'signature' in entry:
            # A run that was already going when the hold began.
            if not same or number in entry['tickets']:
                return
            entry['tickets'].append(number)
        elif not cause or cause['kind'] not in HOLD_CAUSES or not cause['what']:
            if not entry:
                return
            del entries[group]
        elif same:
            entry['tickets'] = ps_compat.unique(entry['tickets'] + [number])
            entry['signature'] = get_signature()
            runner_status.write_log('Issue #{}: second block in a row on the same cause ({}): the ready tickets of its '
                                    'milestone and type are held.'.format(number, text))
        else:
            entries[group] = {'cause': text, 'tickets': [number]}
        _save(entries)


def register_success(issue):
    """A run of 'issue' delivered its work: the next block of its group is a first one again. A
    hold that already began stays."""
    group = _group(issue)
    with _locked():
        entries = _read()
        if group in entries and 'signature' not in entries[group]:
            del entries[group]
            _save(entries)


def _still_blocked(number, open_items):
    """Whether the issue is open and status:blocked. The list lags behind label changes, so an
    issue it does not show blocked is read on its own; one that cannot be read counts as blocked."""
    item = open_items.get(number)
    if ps_compat.has_text(ps_compat.label_names(item), 'status:blocked'):
        return True
    try:
        item = runner_queue.get_issue_data(number)
    except Exception as error:
        runner_status.write_log('Warning: could not read issue #{}, its hold stays: {}'.format(number, error))
        return True
    return (ps_compat.same_text(runner_native.get_opt(item, 'state'), 'open')
            and ps_compat.has_text(ps_compat.label_names(item), 'status:blocked'))


def _end_reason(entry, open_items):
    """Why a hold is over, or ''."""
    if entry['signature'] != get_signature():
        return 'the kit or the configuration of the project changed'
    for number in entry['tickets']:
        if not _still_blocked(number, open_items):
            return '#{} is no longer blocked'.format(number)
    return ''


def get_held_tickets(ready, open_items, read_only=False):
    """The held tickets among the 'ready' issues: {number: cause}. Ends the holds that are over,
    and notifies each hold once, when it first holds a ticket. read_only changes and shows nothing.
    'open_items' is runner_queue.get_open_items."""
    held, ended, unseen = {}, {}, {}
    for group, entry in _read().items():
        if 'signature' not in entry:
            continue
        reason = _end_reason(entry, open_items)
        if reason:
            ended[group] = reason
            continue
        # The body of an untrusted author is not read, not even for its milestone.
        numbers = sorted(_number(issue) for issue in ready
                         if runner_queue.test_trusted_text(open_items.get(_number(issue))) and _group(issue) == group)
        held.update((number, entry['cause']) for number in numbers)
        if numbers and not entry.get('notified'):
            unseen[group] = numbers
    if read_only or not (ended or unseen):
        return held
    texts = []
    # Read again under the lock: only one lane ends a hold or notifies it.
    with _locked():
        entries = _read()
        for group, reason in ended.items():
            if 'signature' in entries.get(group, {}):
                runner_status.write_log('The hold on {} ends: {}.'.format(entries.pop(group)['cause'], reason))
        for group, numbers in unseen.items():
            entry = entries.get(group, {})
            if 'signature' in entry and not entry.get('notified'):
                entry['notified'] = True
                texts.append('{} blocked {}. Held: {}. Unblock one of the blocked tickets once it is fixed.'.format(
                    entry['cause'], _numbers(entry['tickets']), _numbers(numbers)))
        _save(entries)
    for text in texts:
        runner_status.write_log(text)
        runner_notifications.send_notification('hold', text)
    return held
