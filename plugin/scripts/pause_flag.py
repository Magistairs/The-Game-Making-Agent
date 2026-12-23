"""The pause flag <project_dir>/.tgma/state/pause and the drain flag beside it: one reader
each for every script that checks them.

The flag is empty (or not JSON): an indefinite pause, as the human sets it. Or JSON
{"by": "...", "reason": "...", "until": "<ISO-8601 UTC>"}: a timed pause. Once `until` is
past, the flag counts as absent. An agent or a skill pauses with set_pause_flag, which
always needs a duration, so a dead or idle session cannot leave a project paused. Only
stop_runner.py sets one without `until` for another owner: it counts as the human's.
"""
import kit

import datetime
import json
import math
import os


def _text(value):
    """[string]$value: nothing gives ''."""
    if value is None:
        return ''
    return value if isinstance(value, str) else str(value)


def _property(doc, name):
    """(found, value) of a property, whatever the case of its name, as PowerShell reads it."""
    for key, value in doc.items():
        if key.lower() == name:
            return True, value
    return False, None


def get_pause_flag(path, now=None):
    """The flag as {by, reason, until, left}, or None when absent or expired. until and left
    are None for an indefinite pause (an empty flag, unreadable JSON, or no valid `until`)."""
    if not os.path.isfile(path):
        return None
    by = ''
    reason = ''
    until = None
    try:
        text = kit.read_text(path) or ''
        if text.strip():
            doc = json.loads(text)
            if isinstance(doc, dict):
                found, value = _property(doc, 'by')
                if found:
                    by = _text(value)
                found, value = _property(doc, 'reason')
                if found:
                    reason = _text(value)
                found, value = _property(doc, 'until')
                if found:
                    until = kit.parse_time(_text(value))
                    if until is not None:
                        # PowerShell reads the time through a text without fractions.
                        until = until.replace(microsecond=0)
    except Exception:
        pass
    left = None
    if until is not None:
        left = until - (now or kit.utc_now())
        if left <= datetime.timedelta(0):
            return None
    return {'by': by, 'reason': reason, 'until': until, 'left': left}


def test_pause_flag(path):
    """True while the flag exists and has not expired."""
    return bool(get_pause_flag(path))


def get_drain_flag(path):
    """True while the drain flag <project_dir>/.tgma/state/drain exists (docs/runner.md). Its
    content is not read."""
    return bool(path) and os.path.isfile(path)


def format_pause_left(left):
    """1 h 20, 20 min, or <1 min."""
    minutes = int(math.ceil(left.total_seconds() / 60))
    if minutes < 1:
        return '<1 min'
    if minutes < 60:
        return '{} min'.format(minutes)
    return '{} h {:02d}'.format(minutes // 60, minutes % 60)


def format_pause_text(flag):
    """"by present, rate limit fix, 1 h 20 left", or '' for a plain flag without owner or
    reason."""
    if not flag:
        return ''
    parts = []
    if flag.get('by'):
        parts.append('by {}'.format(flag['by']))
    if flag.get('reason'):
        parts.append(flag['reason'])
    if flag.get('left') is not None:
        parts.append('{} left'.format(format_pause_left(flag['left'])))
    return ', '.join(parts)


def remove_expired_pause_flag(path):
    """An expired flag: deleted. Returns the log line, or '' when there was nothing to
    delete."""
    if not os.path.isfile(path) or get_pause_flag(path):
        return ''
    by = '?'
    reason = ''
    try:
        doc = json.loads(kit.read_text(path) or '')
        if isinstance(doc, dict):
            value = _property(doc, 'by')[1]
            if value:
                by = _text(value)
            reason = _text(_property(doc, 'reason')[1])
    except Exception:
        pass
    try:
        os.remove(path)
    except OSError:
        pass
    return 'Pause by {} expired ({}): resumed.'.format(by, reason)


def is_human_pause(flag):
    """True for the human's pause: by 'human' or nobody, or without an end time (an agent's
    always has one), such as the one of stop_runner.py whatever its owner."""
    return flag['left'] is None or flag['by'].lower() in ('', 'human')


def lift_pause_flag(path, by):
    """Ends the pause of this owner, never another one. The timed pause that it replaced, if
    any, comes back: once past its end, it counts as absent."""
    flag = get_pause_flag(path)
    if not flag or flag['by'] != by:
        return
    replaced = kit.read_json(path).get('replaces')
    if replaced:
        kit.write_text_atomic(path, kit.to_json(replaced, None))
    else:
        os.remove(path)


def set_pause_flag(path, by, reason, minutes=0, indefinite=False, replaces=None):
    """Pauses a project. An owner other than the human needs a duration in minutes, except
    with 'indefinite' (stop_runner.py). 'replaces' is the timed pause (get_pause_flag) that
    this one takes the place of, kept for lift_pause_flag."""
    if not by:
        raise kit.KitError('A pause needs an owner (--by).')
    if minutes <= 0 and not indefinite and by.lower() != 'human':
        raise kit.KitError("A pause by '{}' needs a duration (--minutes): only the human "
                           'pauses indefinitely.'.format(by))
    doc = {'by': by, 'reason': reason}
    if minutes > 0:
        until = kit.utc_now() + datetime.timedelta(minutes=minutes)
        doc['until'] = kit.format_time(until.replace(microsecond=0))
    if replaces:
        doc['replaces'] = {'by': replaces['by'], 'reason': replaces['reason'], 'until': kit.format_time(replaces['until'])}
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='') as handle:
        handle.write(kit.to_json(doc, None))
