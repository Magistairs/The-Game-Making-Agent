"""Desktop notifications of the runner and the run summary.
"""
import os

import auto_lane_filter
import kit
import notify
import runner_native
import runner_state
import runner_status

# Script-level variables of the PowerShell file. Other modules read them as
# runner_notifications.NAME.
# The file that remembers what the human was last told awaits them. None: 'notified-your-turn'
# in the state folder of the configured project (see _your_turn_file).
YOUR_TURN_FILE = None
NOTIFY_WARNED = False
END_NOTIFIED = False


def reset():
    """Forgets what this run notified. Called by the tests."""
    global YOUR_TURN_FILE, NOTIFY_WARNED, END_NOTIFIED
    YOUR_TURN_FILE = None
    NOTIFY_WARNED = False
    END_NOTIFIED = False


def _windows():
    return os.name == 'nt'


def _your_turn_file():
    return YOUR_TURN_FILE or os.path.join(runner_state.STATE_DIR, 'notified-your-turn')


def _read_text(path):
    with open(path, encoding='utf-8-sig', newline='') as stream:
        return stream.read()


def _label_names(item):
    return [str(runner_native.get_opt(label, 'name', '')) for label in runner_native._list(runner_native.get_opt(item, 'labels'))]


def test_notification_on(kind=''):
    """Every kind of notification is on, except start and end on Linux, where the tray
    (tray.py) already notifies tickets that start and end."""
    return _windows() or str(kind).lower() not in ('start', 'end')


def send_notification(kind='', message=''):
    """Shows a desktop notification that names the project. A failure is logged and never
    stops the runner. Returns True if the toast was shown."""
    global NOTIFY_WARNED
    try:
        if not test_notification_on(kind):
            return False
        title = 'tgma ' + os.path.basename(runner_state.PROJECT_DIR)
        if runner_state.DRY_RUN:
            runner_status.write_log("Dry run: would notify '{}: {}'.".format(title, message))
            return False
        notify.notify(title, message)
        runner_status.write_log("Notified '{}: {}'.".format(title, message))
        return True
    except Exception as error:
        # Once per run: a desktop without notifications would fill the log.
        if not NOTIFY_WARNED:
            NOTIFY_WARNED = True
            runner_status.write_log('Warning: could not show the notification: {}'.format(error))
        return False


def get_pr_to_present_count():
    """The same selection as the present skill."""
    issues = runner_native._list(runner_native.invoke_gh_json(
        ['issue', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json', 'number,labels,body']))
    prs = runner_native._list(runner_native.invoke_gh_json(
        ['pr', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json',
         'number,headRefName,headRefOid,baseRefName,labels,body,closingIssuesReferences,isCrossRepository,url']))
    return len(auto_lane_filter.get_prs_to_present(runner_state.PROJECT_DIR, prs, issues))


def get_triage_count():
    """Issues that wait for triage (status:proposed, status:discuss, or no status:* label),
    as the triage skill."""
    count = 0
    issues = runner_native._list(runner_native.invoke_gh_json(
        ['issue', 'list', '--state', 'open', '--limit', kit.GH_LIST_LIMIT, '--json', 'number,labels']))
    for issue in issues:
        if not issue:
            continue
        names = [name.lower() for name in _label_names(issue)]
        if 'status:proposed' in names or 'status:discuss' in names or not [name for name in names if name.startswith('status:')]:
            count += 1
    return count


def format_your_turn(present=0, triage=0):
    """What awaits the human, in words: '2 PRs to present, 1 issue to triage'. Empty for
    nothing."""
    parts = []
    if present > 0:
        parts.append('{} {} to present'.format(present, 'PR' if present == 1 else 'PRs'))
    if triage > 0:
        parts.append('{} {} to triage'.format(triage, 'issue' if triage == 1 else 'issues'))
    return ', '.join(parts)


def save_your_turn(text=''):
    """Remembers what the human was last told awaits them, so that the same counts are not
    notified again at each start. Nothing awaiting clears it."""
    file = _your_turn_file()
    try:
        if text:
            runner_status.write_utf8_file(file, text)
        elif os.path.exists(file):
            os.remove(file)
    except Exception as error:
        runner_status.write_log('Warning: could not remember what was notified: {}'.format(error))


def send_your_turn_notification():
    """At the end of a run that showed no end notification and was not paused: tells the
    human that PRs wait for presentation or issues for triage, once while these counts do
    not change."""
    # Paused: the runner calls nothing, GitHub included.
    if END_NOTIFIED or runner_state.DRY_RUN or runner_status.test_paused() or not test_notification_on('yourTurn'):
        return
    try:
        text = format_your_turn(get_pr_to_present_count(), get_triage_count())
    except Exception as error:
        runner_status.write_log('Warning: could not count what awaits you: {}'.format(error))
        return
    if not text:
        save_your_turn('')
        return
    file = _your_turn_file()
    if os.path.exists(file) and _read_text(file) == text:
        return
    # Batched: one alert per notifyIntervalMinutes (default 120, 0 = no limit), by the age of
    # the notified file, unless the runner is stalled (nothing ready left). A held back text
    # is not saved: the next alert counts everything that waits.
    stalled = runner_state.SLOT['summary']['reason'] == 'no ready ticket left'
    interval = runner_native._int(runner_native.get_opt(runner_state.CONFIG, 'notifyIntervalMinutes', 120))
    if (not stalled and interval > 0 and os.path.exists(file)
            and (kit.utc_now().timestamp() - os.path.getmtime(file)) / 60 < interval):
        runner_status.write_log('Your turn held back: the last alert is less than {} minutes old.'.format(interval))
        return
    if send_notification('yourTurn', 'your turn: {}'.format(text)):
        save_your_turn(text)


def send_end_notification():
    """The summary of a run that worked on a ticket or crashed. Other runs show nothing.
    The last notified error is kept until a run ends without an error, so that a lasting one
    is not shown again at each start. A run that finished a ticket is always summarized."""
    global END_NOTIFIED
    summary = runner_state.SLOT['summary']
    last_error = os.path.join(runner_state.STATE_DIR, 'notified-error')
    try:
        if os.path.exists(last_error):
            if not summary['crashed']:
                if not runner_state.DRY_RUN:
                    os.remove(last_error)
            elif summary['done'] == 0 and _read_text(last_error) == summary.get('error'):
                runner_status.write_log('No notification: this error was already notified.')
                return
    except Exception as error:
        runner_status.write_log('Warning: could not read or clear the last notified error: {}'.format(error))
    if not (summary['started'] or summary['crashed']) or not test_notification_on('end'):
        return
    parts = ['{} done'.format(summary['done']), '{} blocked'.format(summary['blocked'])]
    your_turn = None
    try:
        count = get_pr_to_present_count()
        parts.append('{} {} to present'.format(count, 'PR' if count == 1 else 'PRs'))
        triage = get_triage_count()
        if triage > 0:
            parts.append(format_your_turn(0, triage))
        your_turn = format_your_turn(count, triage)
    except Exception as error:
        # GitHub may be the reason of a crash: the toast goes without this number.
        runner_status.write_log('Warning: could not count the PRs to present: {}'.format(error))
    shown = send_notification('end', '{} - {}'.format(', '.join(parts), summary['reason']))
    if shown:
        # The end notification told what awaits: no separate one for the same counts.
        END_NOTIFIED = True
        if your_turn is not None:
            save_your_turn(your_turn)
    if not (shown and summary['crashed']):
        return
    try:
        runner_status.write_utf8_file(last_error, summary.get('error') or '')
    except Exception as error:
        runner_status.write_log('Warning: could not remember the notified error: {}'.format(error))


def set_run_crash(prefix='', error_text=''):
    """Records a crash for the end notification, with the error in one line."""
    summary = runner_state.SLOT['summary']
    line = ' '.join(str(error_text or '').split())
    # Compared between runs: the whole text, without the prefix, which can name a ticket.
    summary['error'] = line
    if len(line) > 150:
        line = line[:150] + '...'
    summary['crashed'] = True
    summary['reason'] = '{}: {}'.format(prefix, line)
